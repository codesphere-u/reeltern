"""End-to-end autonomous video production, closed-loop self-healing QA, and multi-format batching."""
import time
import uuid

from .director import DIRECTOR_STYLES, audit_job_render, auto_repair_plan
from .media import atomic_json, read_json
from .render import Renderer
from .scriptwriter import create_storyboard
from .sourcing import source_visuals_for_storyboard
from .tts import synthesize_storyboard_narration
from .workspace import PRESETS


def self_heal_job(ws, renderer, job_id, *, max_rounds=2, preview=False):
    """Audit a completed render job and autonomously repair + re-render until QA passes."""
    if type(max_rounds) is not int or not 1 <= max_rounds <= 4:
        raise ValueError('max_rounds must be an integer between 1 and 4')
    current_job = renderer.status(job_id)
    if current_job['status'] != 'complete':
        raise ValueError('Self-healing requires a completed render job')

    history = []
    audit = audit_job_render(ws, renderer, job_id)
    history.append({
        'round': 0,
        'job_id': job_id,
        'plan_id': current_job['plan_id'],
        'passed': audit['passed'],
        'quality_score': audit['quality_score'],
        'grade_letter': audit['grade_letter'],
        'issues': list(audit['issues']),
        'applied_repairs': [],
    })

    final_job = current_job
    final_audit = audit
    final_plan_id = current_job['plan_id']

    for round_idx in range(1, max_rounds + 1):
        if final_audit['passed']:
            break
        repaired = auto_repair_plan(ws, final_plan_id, final_audit)
        if repaired is None:
            break
        new_plan = repaired['plan']
        if new_plan['id'] == final_plan_id:
            break
        submitted = renderer.submit(new_plan['id'], preview=bool(preview))
        completed = renderer.wait(submitted['id'])
        if completed['status'] != 'complete':
            raise RuntimeError(completed.get('error', 'Self-healing repair render failed'))
        next_audit = audit_job_render(ws, renderer, completed['id'])
        history.append({
            'round': round_idx,
            'job_id': completed['id'],
            'plan_id': new_plan['id'],
            'passed': next_audit['passed'],
            'quality_score': next_audit['quality_score'],
            'grade_letter': next_audit['grade_letter'],
            'issues': list(next_audit['issues']),
            'applied_repairs': repaired['applied_repairs'],
        })
        final_job = completed
        final_audit = next_audit
        final_plan_id = new_plan['id']

    return {
        'initial_job_id': job_id,
        'final_job': final_job,
        'final_plan_id': final_plan_id,
        'final_audit': final_audit,
        'healed': len(history) > 1 and (final_audit['quality_score'] > history[0]['quality_score'] or final_audit['passed']),
        'rounds': history,
    }


def autopilot_produce(
    ws,
    topic,
    *,
    script='',
    director_style='viral_reel',
    preset=None,
    formats=None,
    target_seconds=25.0,
    language='en',
    llm_provider='auto',
    llm_model=None,
    llm_api_key=None,
    llm_base_url=None,
    voice_engine='auto',
    voice='',
    voice_rate=1.0,
    media_source='auto',
    media_dir=None,
    asset_ids=None,
    music_asset_id=None,
    ambient_music=True,
    render=True,
    preview=False,
    self_heal=True,
    max_repair_rounds=2,
    renderer=None,
):
    """Autonomous zero-to-video pipeline: Topic -> Storyboard -> TTS -> Visuals -> Plan -> Render -> Self-Heal QA."""
    if director_style not in DIRECTOR_STYLES:
        raise ValueError(f'Director style must be one of {", ".join(DIRECTOR_STYLES)}')
    profile = DIRECTOR_STYLES[director_style]
    primary_preset = preset or profile['preset']
    if primary_preset not in PRESETS:
        raise ValueError(f'Unsupported preset: {primary_preset}')

    target_presets = [primary_preset]
    if formats:
        target_presets = []
        for fmt in formats:
            if fmt not in PRESETS:
                raise ValueError(f'Unsupported format preset: {fmt}')
            if fmt not in target_presets:
                target_presets.append(fmt)

    run_id = uuid.uuid4().hex
    started = time.monotonic()
    manifest = {
        'id': run_id,
        'status': 'running',
        'topic': topic,
        'director_style': director_style,
        'presets': target_presets,
        'created_at': time.time(),
        'stages': [],
    }
    run_path = ws.path('autopilot_runs', run_id)
    atomic_json(run_path, manifest)

    owns_renderer = False
    active_renderer = renderer

    try:
        # Stage 1: Storyboard & Social Metadata
        storyboard = create_storyboard(
            topic,
            script=script,
            style=director_style,
            target_seconds=target_seconds,
            language=language,
            llm_provider=llm_provider,
            llm_model=llm_model,
            llm_api_key=llm_api_key,
            llm_base_url=llm_base_url,
        )
        manifest['storyboard'] = storyboard
        manifest['stages'].append({'stage': 'storyboard', 'status': 'complete', 'scene_count': len(storyboard['scenes']), 'provider': storyboard['provider']})
        atomic_json(run_path, manifest)

        # Stage 2: Per-Scene Voiceover Synthesis & Precision Synced Transcript
        narration = synthesize_storyboard_narration(
            ws,
            storyboard,
            engine=voice_engine,
            voice=voice,
            rate=voice_rate,
        )
        manifest['narration'] = {
            'engine': narration['engine'],
            'voice': narration['voice'],
            'asset_id': narration['audio_asset']['id'],
            'transcript_id': narration['transcript']['id'],
            'total_duration': narration['total_duration'],
            'scene_timings': narration['scene_timings'],
        }
        manifest['stages'].append({'stage': 'voiceover', 'status': 'complete', 'engine': narration['engine'], 'duration': narration['total_duration']})
        atomic_json(run_path, manifest)

        # Stage 3: Music Bed (custom or deterministic offline ambient harmonic pad)
        resolved_music_id = music_asset_id
        music_origin = 'custom' if music_asset_id else 'none'
        if resolved_music_id is None and ambient_music:
            amb = ws.create_ambient_music(duration=max(8.0, narration['total_duration'] + 2.0), mood=director_style)
            resolved_music_id = amb['id']
            music_origin = f'ambient:{director_style}'
        manifest['music'] = {'asset_id': resolved_music_id, 'origin': music_origin}

        # Stage 4: Build Reversible Multi-Track Plans (+ Optional Multi-Format Batch)
        transition = profile['transition']
        transition_dur = float(profile['transition_duration'])
        overlap_comp = transition_dur if transition != 'cut' else 0.0

        variants = []
        for fmt in target_presets:
            sourced = source_visuals_for_storyboard(
                ws,
                storyboard,
                narration['scene_timings'],
                preset=fmt,
                style=director_style,
                media_source=media_source,
                media_dir=media_dir,
                asset_ids=asset_ids,
                transition_overlap=overlap_comp,
                grade=profile['grade'],
            )
            clips = sourced['clips']
            # Smart fit mode: blur_fill if aspect mismatch on local/stock footage, cover/contain otherwise.
            w, h = PRESETS[fmt]
            target_ratio = w / h
            clip_assets = [ws.asset(c['asset_id']) for c in clips]
            mismatch = any(abs((a['width'] / max(1, a['height'])) - target_ratio) > 0.45 for a in clip_assets)
            fit = 'blur_fill' if mismatch else 'cover'

            plan = ws.create_plan(
                clips,
                preset=fmt,
                fit=fit,
                notes=f'Autopilot [{director_style}] {storyboard["title"][:120]}',
                transcript_ids=[narration['transcript']['id']],
                transition=transition,
                transition_duration=transition_dur,
                normalize_audio=True,
                caption_mode='both',
                caption_style=profile['caption_style'],
                voice_cleanup=True,
                progress_bar=profile['progress_bar'],
                progress_color=profile['progress_color'],
                music_asset_id=resolved_music_id,
                music_volume=profile['music_volume'],
                music_ducking=True,
                narration_asset_id=narration['audio_asset']['id'],
                narration_volume=1.0,
                clip_audio_volume=0.0,
            )
            variants.append({
                'preset': fmt,
                'initial_plan_id': plan['id'],
                'final_plan_id': plan['id'],
                'plan': plan,
                'provenance': sourced['provenance'],
            })

        manifest['stages'].append({'stage': 'plan', 'status': 'complete', 'variants': len(variants)})
        atomic_json(run_path, manifest)

        # Stage 5: Render + Closed-Loop Autonomous Self-Healing QA
        if render:
            if active_renderer is None:
                active_renderer = Renderer(ws)
                owns_renderer = True
            for variant in variants:
                job = active_renderer.submit(variant['initial_plan_id'], preview=bool(preview))
                done = active_renderer.wait(job['id'])
                if done['status'] != 'complete':
                    raise RuntimeError(done.get('error', f'Render failed for preset {variant["preset"]}'))
                if self_heal:
                    healed = self_heal_job(
                        ws,
                        active_renderer,
                        done['id'],
                        max_rounds=max_repair_rounds,
                        preview=bool(preview),
                    )
                    variant['job'] = healed['final_job']
                    variant['final_plan_id'] = healed['final_plan_id']
                    variant['audit'] = healed['final_audit']
                    variant['self_heal'] = {
                        'healed': healed['healed'],
                        'rounds': healed['rounds'],
                    }
                else:
                    audit = audit_job_render(ws, active_renderer, done['id'])
                    variant['job'] = done
                    variant['audit'] = audit
                    variant['self_heal'] = {'healed': False, 'rounds': []}
            manifest['stages'].append({'stage': 'render_and_qa', 'status': 'complete'})

        manifest['variants'] = variants
        manifest['primary'] = variants[0] if variants else None
        manifest['social'] = storyboard.get('social', {})
        manifest['elapsed_seconds'] = round(time.monotonic() - started, 2)
        manifest['status'] = 'complete'
        atomic_json(run_path, manifest)
        return manifest
    except Exception as exc:
        manifest['status'] = 'failed'
        manifest['error'] = str(exc)
        manifest['elapsed_seconds'] = round(time.monotonic() - started, 2)
        atomic_json(run_path, manifest)
        raise
    finally:
        if owns_renderer and active_renderer is not None:
            active_renderer.close()


def list_autopilot_runs(ws, limit=20):
    """List recent durable autopilot runs in workspace."""
    files = sorted((ws.root / 'autopilot_runs').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    runs = []
    for p in files[:max(1, min(100, int(limit)))]:
        try:
            data = read_json(p)
            primary = data.get('primary') or {}
            audit = primary.get('audit') or {}
            job = primary.get('job') or {}
            runs.append({
                'id': data.get('id', p.stem),
                'status': data.get('status'),
                'topic': data.get('topic'),
                'director_style': data.get('director_style'),
                'presets': data.get('presets', []),
                'created_at': data.get('created_at'),
                'elapsed_seconds': data.get('elapsed_seconds'),
                'quality_score': audit.get('quality_score'),
                'grade_letter': audit.get('grade_letter'),
                'output': job.get('output'),
                'final_plan_id': primary.get('final_plan_id'),
                'error': data.get('error'),
            })
        except Exception:
            continue
    return runs


def get_autopilot_run(ws, run_id):
    return ws.read('autopilot_runs', run_id)
