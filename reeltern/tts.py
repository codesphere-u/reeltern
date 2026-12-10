"""Multi-engine per-scene Voiceover TTS synthesizer with exact duration & word-timing sync."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid

from .media import ff, key, probe
from .scriptwriter import strip_pause_tags

TTS_ENGINES = ('auto', 'macos_say', 'edge', 'openai', 'synth')
_PAUSE_SPLIT_RE = re.compile(r'(\[pause(?::(\d+(?:\.\d+)?))?\])', re.IGNORECASE)


def available_tts_engines():
    """Report which voiceover synthesis backends are ready on this machine."""
    return {
        'macos_say': shutil.which('say') is not None,
        'edge': importlib.util.find_spec('edge_tts') is not None,
        'openai': bool(os.environ.get('OPENAI_API_KEY') or os.environ.get('REELTERN_TTS_API_KEY')),
        'synth': True,
    }


def resolve_tts_engine(requested='auto'):
    if requested not in TTS_ENGINES:
        raise ValueError(f'TTS engine must be one of {", ".join(TTS_ENGINES)}')
    if requested != 'auto':
        return requested
    avail = available_tts_engines()
    # Local-first default: use native macOS speech when present, else deterministic offline synth.
    if avail['macos_say']:
        return 'macos_say'
    return 'synth'


def _word_timings_for_span(text, start, end):
    words = [w for w in strip_pause_tags(text).split() if w]
    if not words or end <= start:
        return []
    weights = [max(2, len(re.sub(r'[^A-Za-z0-9]', '', w))) for w in words]
    total_w = float(sum(weights))
    span = end - start
    cursor = start
    out = []
    for idx, (word, wt) in enumerate(zip(words, weights)):
        dur = span * (wt / total_w)
        w_end = end if idx == len(words) - 1 else min(end, cursor + dur)
        if w_end - cursor >= 0.015:
            out.append({'word': word, 'start': round(cursor, 3), 'end': round(w_end, 3)})
        cursor = w_end
    return out


def _render_silence_wav(out_path, duration, work_dir):
    dur = max(0.05, float(duration))
    ff([
        '-f', 'lavfi', '-i', f'anullsrc=r=48000:cl=stereo:d={dur:.4f}',
        '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
        str(out_path),
    ], work_dir)
    return out_path


def _normalize_to_wav(src_path, out_path, work_dir, rate=1.0):
    af = ['aresample=48000', 'aformat=channel_layouts=stereo']
    if abs(rate - 1.0) > 1e-3:
        r = max(0.5, min(2.0, float(rate)))
        af.append(f'atempo={r:.4f}')
    ff([
        '-i', str(src_path),
        '-vn', '-af', ','.join(af),
        '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
        str(out_path),
    ], work_dir)
    return out_path


def _synth_segment_macos_say(text, out_wav, work_dir, voice='', rate=1.0):
    say_bin = shutil.which('say')
    if not say_bin:
        raise RuntimeError('macOS say command is not available on this OS')
    aiff_path = work_dir / f'say-{uuid.uuid4().hex[:10]}.aiff'
    wpm = int(round(185 * max(0.65, min(1.5, float(rate)))))
    cmd = [say_bin, '-r', str(wpm), '-o', str(aiff_path)]
    if voice and voice not in ('auto', 'default'):
        cmd += ['-v', str(voice)]
    cmd.append(text)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0 or not aiff_path.is_file():
        aiff_path.unlink(missing_ok=True)
        raise RuntimeError(f'macOS say synthesis failed: {(proc.stderr or proc.stdout).strip()[:200]}')
    try:
        _normalize_to_wav(aiff_path, out_wav, work_dir, rate=1.0)
    finally:
        aiff_path.unlink(missing_ok=True)
    return out_wav


def _synth_segment_edge(text, out_wav, work_dir, voice='', rate=1.0):
    try:
        import edge_tts
    except ImportError as exc:
        raise RuntimeError('Install edge-tts to use the edge voice engine (pip install edge-tts)') from exc
    voice_name = voice if (voice and voice not in ('auto', 'default')) else 'en-US-AndrewNeural'
    pct = int(round((max(0.5, min(2.0, float(rate))) - 1.0) * 100))
    rate_str = f'{pct:+d}%'
    mp3_path = work_dir / f'edge-{uuid.uuid4().hex[:10]}.mp3'

    async def _run():
        comm = edge_tts.Communicate(text, voice=voice_name, rate=rate_str)
        word_events = []
        with mp3_path.open('wb') as f:
            async for chunk in comm.stream():
                ctype = chunk.get('type')
                if ctype == 'audio':
                    f.write(chunk['data'])
                elif ctype == 'WordBoundary':
                    offset_s = float(chunk['offset']) / 1e7
                    dur_s = float(chunk['duration']) / 1e7
                    word_events.append({
                        'word': str(chunk['text']).strip(),
                        'start': offset_s,
                        'end': offset_s + max(0.03, dur_s),
                    })
        return word_events

    try:
        word_events = asyncio.run(_run())
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            word_events = loop.run_until_complete(_run())
        finally:
            loop.close()
    try:
        _normalize_to_wav(mp3_path, out_wav, work_dir, rate=1.0)
    finally:
        mp3_path.unlink(missing_ok=True)
    return out_wav, word_events


def _synth_segment_openai(text, out_wav, work_dir, voice='', rate=1.0, api_key=None, base_url=None):
    key_val = api_key or os.environ.get('REELTERN_TTS_API_KEY') or os.environ.get('OPENAI_API_KEY') or ''
    if not key_val:
        raise RuntimeError('OpenAI TTS requires OPENAI_API_KEY or REELTERN_TTS_API_KEY')
    root = (base_url or os.environ.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1').rstrip('/')
    voice_name = voice if (voice and voice not in ('auto', 'default')) else 'alloy'
    payload = {
        'model': os.environ.get('REELTERN_TTS_MODEL', 'gpt-4o-mini-tts'),
        'input': text,
        'voice': voice_name,
        'speed': max(0.5, min(2.0, float(rate))),
        'response_format': 'wav',
    }
    req = urllib.request.Request(
        f'{root}/audio/speech',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Authorization': f'Bearer {key_val}', 'Content-Type': 'application/json'},
        method='POST',
    )
    raw_path = work_dir / f'oai-{uuid.uuid4().hex[:10]}.wav'
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            raw_path.write_bytes(resp.read())
        _normalize_to_wav(raw_path, out_wav, work_dir, rate=1.0)
    except urllib.error.URLError as exc:
        raise RuntimeError(f'OpenAI TTS failed: {exc}') from exc
    finally:
        raw_path.unlink(missing_ok=True)
    return out_wav


def _synth_segment_offline(text, out_wav, work_dir, rate=1.0):
    """Deterministic spoken-cadence tone envelope fallback for headless/CI environments without OS TTS."""
    words = max(1, len(strip_pause_tags(text).split()))
    dur = max(0.8, min(20.0, (words / (2.6 * max(0.5, min(2.0, float(rate))))) + 0.25))
    # Modulated formant-like warm voice envelope so loudness metering & sidechain ducking react realistically.
    expr = (
        f"0.22*(0.55+0.45*sin(2*PI*3.2*t))*"
        f"(0.55*sin(2*PI*195*t)+0.30*sin(2*PI*390*t)+0.15*sin(2*PI*585*t))"
    )
    ff([
        '-f', 'lavfi', '-i', f"aevalsrc='{expr}|{expr}':s=48000:d={dur:.4f}",
        '-af', f'bandpass=f=420:w=500,afade=t=in:st=0:d=0.04,afade=t=out:st={max(0.0, dur - 0.06):.4f}:d=0.06',
        '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
        str(out_wav),
    ], work_dir)
    return out_wav


def _synthesize_text_chunk(text, out_wav, work_dir, *, engine, voice='', rate=1.0):
    """Synthesize one non-empty spoken phrase and return (wav_path, optional_word_events)."""
    if engine == 'macos_say':
        return _synth_segment_macos_say(text, out_wav, work_dir, voice=voice, rate=rate), None
    if engine == 'edge':
        return _synth_segment_edge(text, out_wav, work_dir, voice=voice, rate=rate)
    if engine == 'openai':
        return _synth_segment_openai(text, out_wav, work_dir, voice=voice, rate=rate), None
    return _synth_segment_offline(text, out_wav, work_dir, rate=rate), None


def synthesize_storyboard_narration(
    ws,
    storyboard,
    *,
    engine='auto',
    voice='',
    rate=1.0,
):
    """Synthesize per-scene narration, stitch master audio, register synced transcript with word timings."""
    resolved = resolve_tts_engine(engine)
    scenes = storyboard.get('scenes') or []
    if not scenes:
        raise ValueError('Storyboard has no scenes to narrate')

    tts_root = ws.root / 'analysis' / 'tts'
    tts_root.mkdir(parents=True, exist_ok=True)
    run_key = key({
        'engine': resolved,
        'voice': voice,
        'rate': round(float(rate), 3),
        'narrations': [(s['scene_id'], s['narration'], s.get('pause_after', 0.25)) for s in scenes],
        'v': 1,
    })
    work_dir = tts_root / f'tts-{run_key[:14]}-{uuid.uuid4().hex[:6]}'
    work_dir.mkdir(parents=True, exist_ok=True)

    wav_parts = []
    scene_timings = []
    cues = []
    cursor = 0.0
    used_engine = resolved

    try:
        for idx, scene in enumerate(scenes):
            raw_text = str(scene['narration']).strip()
            scene_start = cursor
            # Split inline [pause:X] markers cleanly so pauses are sample-accurate.
            pieces = _PAUSE_SPLIT_RE.split(raw_text)
            spoken_words_all = []
            i = 0
            while i < len(pieces):
                part = pieces[i]
                if part and _PAUSE_SPLIT_RE.fullmatch(part):
                    pause_val = float(pieces[i + 1] or 0.45)
                    pause_val = max(0.08, min(3.0, pause_val))
                    p_wav = work_dir / f'p-{idx:02d}-{len(wav_parts):03d}.wav'
                    _render_silence_wav(p_wav, pause_val, work_dir)
                    dur = probe(p_wav, allow_audio_only=True)['duration']
                    wav_parts.append(p_wav)
                    cursor += dur
                    i += 2
                    continue
                cleaned = ' '.join((part or '').split())
                if cleaned:
                    seg_wav = work_dir / f's-{idx:02d}-{len(wav_parts):03d}.wav'
                    try:
                        _, word_events = _synthesize_text_chunk(
                            cleaned, seg_wav, work_dir, engine=used_engine, voice=voice, rate=rate,
                        )
                    except Exception:
                        if engine == 'auto' and used_engine != 'synth':
                            used_engine = 'synth'
                            _, word_events = _synthesize_text_chunk(
                                cleaned, seg_wav, work_dir, engine='synth', voice=voice, rate=rate,
                            )
                        else:
                            raise
                    seg_dur = probe(seg_wav, allow_audio_only=True)['duration']
                    wav_parts.append(seg_wav)
                    if word_events:
                        for w in word_events:
                            w_s = cursor + float(w['start'])
                            w_e = min(cursor + seg_dur, cursor + float(w['end']))
                            if w['word'] and w_e - w_s >= 0.015:
                                spoken_words_all.append({'word': w['word'], 'start': round(w_s, 3), 'end': round(w_e, 3)})
                    else:
                        spoken_words_all.extend(_word_timings_for_span(cleaned, cursor, cursor + seg_dur))
                    cursor += seg_dur
                i += 1

            spoken_end = cursor
            pause_after = float(scene.get('pause_after', 0.25))
            if pause_after > 0.04:
                gap_wav = work_dir / f'gap-{idx:02d}.wav'
                _render_silence_wav(gap_wav, pause_after, work_dir)
                gap_dur = probe(gap_wav, allow_audio_only=True)['duration']
                wav_parts.append(gap_wav)
                cursor += gap_dur

            scene_timings.append({
                'scene_id': scene['scene_id'],
                'start': round(scene_start, 3),
                'spoken_end': round(spoken_end, 3),
                'end': round(cursor, 3),
                'duration': round(cursor - scene_start, 3),
            })
            plain = strip_pause_tags(raw_text)
            if plain and spoken_end > scene_start + 0.02:
                cue = {'start': round(scene_start, 3), 'end': round(spoken_end, 3), 'text': plain}
                if spoken_words_all:
                    cue['words'] = spoken_words_all
                cues.append(cue)

        concat_txt = work_dir / 'concat.txt'
        concat_txt.write_text(''.join(f"file '{p.name}'\n" for p in wav_parts), encoding='utf-8')
        master_wav = tts_root / f'narration-{run_key[:16]}.wav'
        master_tmp = work_dir / 'master.wav'
        ff([
            '-f', 'concat', '-safe', '1', '-i', str(concat_txt),
            '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
            str(master_tmp),
        ], work_dir)
        shutil.copyfile(master_tmp, master_wav)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    previous_root = ws.media_root
    try:
        ws.media_root = None
        audio_asset = ws.import_audio(master_wav)
    finally:
        ws.media_root = previous_root

    from . import transcript as transcript_mod
    prov = f'Synthesized narration ({used_engine}); scene-synced cues with word timings'
    transcript_doc = transcript_mod.register(ws, audio_asset['id'], cues, provenance=prov)

    return {
        'engine': used_engine,
        'voice': voice or 'default',
        'audio_asset': audio_asset,
        'transcript': transcript_doc,
        'scene_timings': scene_timings,
        'total_duration': round(audio_asset['duration'], 3),
    }
