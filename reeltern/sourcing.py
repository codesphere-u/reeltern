"""Intelligent scene-to-visual sourcing: local library matching, optional stock APIs, and motion cards."""
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

from .workspace import IMAGE_EXTS, PRESETS, VIDEO_EXTS

MEDIA_SOURCES = ('auto', 'local', 'pexels', 'pixabay', 'procedural')
MAX_STOCK_DOWNLOAD_BYTES = 120 * 1024 * 1024

STYLE_PALETTES = {
    'viral_reel': [
        ('#0f172a', '#1e293b', '#38bdf8'),
        ('#1e1b4b', '#312e81', '#a78bfa'),
        ('#0c1f2e', '#164e63', '#22d3ee'),
        ('#1c1917', '#292524', '#f59e0b'),
    ],
    'cinematic': [
        ('#0b1120', '#1e293b', '#f59e0b'),
        ('#111827', '#1f2937', '#38bdf8'),
        ('#171717', '#262626', '#fbbf24'),
        ('#0f172a', '#1e293b', '#94a3b8'),
    ],
    'tutorial': [
        ('#0f172a', '#1e293b', '#22c55e'),
        ('#0b192c', '#162c46', '#38bdf8'),
        ('#111827', '#1f2937', '#10b981'),
        ('#0f172a', '#1e293b', '#60a5fa'),
    ],
    'documentary': [
        ('#1c1917', '#292524', '#f59e0b'),
        ('#18181b', '#27272a', '#eab308'),
        ('#141e27', '#203239', '#d97706'),
        ('#1f2937', '#374151', '#fbbf24'),
    ],
    'noir_trailer': [
        ('#09090b', '#18181b', '#e2e8f0'),
        ('#111113', '#27272a', '#cbd5e1'),
        ('#0a0a0c', '#1c1917', '#f8fafc'),
        ('#0f172a', '#1e293b', '#94a3b8'),
    ],
}


def _tokenize(text):
    return set(re.findall(r'[a-z0-9]{2,}', str(text or '').lower()))


def _safe_public_url(url):
    try:
        p = urllib.parse.urlsplit(str(url or '').strip())
    except ValueError:
        return None
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
        return None
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, '', ''))


def _download_stock_video(ws, download_url, cache_hint):
    parsed = urllib.parse.urlsplit(download_url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Stock video URL must be clean HTTPS without credentials')
    stock_dir = ws.root / 'analysis' / 'stock'
    stock_dir.mkdir(parents=True, exist_ok=True)
    digest_name = hashlib.sha256(f'{cache_hint}:{download_url}'.encode('utf-8')).hexdigest()[:20]
    target = stock_dir / f'stock-{digest_name}.mp4'
    if not target.is_file():
        tmp = stock_dir / f'stock-{digest_name}.tmp'
        req = urllib.request.Request(download_url, headers={'User-Agent': 'Reeltern/0.8'})
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, tmp.open('wb') as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_STOCK_DOWNLOAD_BYTES:
                        raise ValueError('Stock clip exceeded 120 MiB safety cap')
                    out.write(chunk)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
    prev = ws.media_root
    try:
        ws.media_root = None
        return ws.import_media(target)
    finally:
        ws.media_root = prev


def _search_pexels(query, orientation, api_key, per_page=6):
    params = urllib.parse.urlencode({
        'query': query,
        'orientation': orientation,
        'per_page': per_page,
        'size': 'medium',
    })
    req = urllib.request.Request(
        f'https://api.pexels.com/videos/search?{params}',
        headers={'Authorization': api_key, 'User-Agent': 'Reeltern/0.8'},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read(1_048_576).decode('utf-8'))
    results = []
    for vid in data.get('videos') or []:
        files = [f for f in (vid.get('video_files') or []) if f.get('file_type') == 'video/mp4' and f.get('link')]
        if not files:
            continue
        files.sort(key=lambda f: abs((f.get('width') or 0) - 1080))
        best = files[0]
        results.append({
            'provider': 'pexels',
            'download_url': best['link'],
            'duration': float(vid.get('duration') or 0),
            'width': int(best.get('width') or 0),
            'height': int(best.get('height') or 0),
            'attribution': {
                'provider': 'Pexels',
                'creator': (vid.get('user') or {}).get('name') or 'Unknown',
                'page': _safe_public_url(vid.get('url')),
            },
        })
    return results


def _search_pixabay(query, orientation, api_key, per_page=6):
    params = urllib.parse.urlencode({
        'key': api_key,
        'q': query,
        'per_page': per_page,
        'safesearch': 'true',
    })
    req = urllib.request.Request(
        f'https://pixabay.com/api/videos/?{params}',
        headers={'User-Agent': 'Reeltern/0.8'},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read(1_048_576).decode('utf-8'))
    results = []
    for hit in data.get('hits') or []:
        vids = hit.get('videos') or {}
        choice = vids.get('medium') or vids.get('large') or vids.get('small') or {}
        if not choice.get('url'):
            continue
        results.append({
            'provider': 'pixabay',
            'download_url': choice['url'],
            'duration': float(hit.get('duration') or 0),
            'width': int(choice.get('width') or 0),
            'height': int(choice.get('height') or 0),
            'attribution': {
                'provider': 'Pixabay',
                'creator': hit.get('user') or 'Unknown',
                'page': _safe_public_url(hit.get('pageURL')),
            },
        })
    return results


def _index_local_pool(ws, media_dir, asset_ids, preset):
    """Collect local video & image assets into a scored candidate pool."""
    pool = []
    seen_ids = set()

    def _add_asset(asset, origin_label):
        if asset['id'] in seen_ids:
            return
        if asset.get('kind') == 'audio' or asset.get('width', 0) <= 0:
            return
        seen_ids.add(asset['id'])
        name_text = f"{asset.get('name', '')} {asset.get('source_image_name', '')} {origin_label}"
        pool.append({
            'asset': asset,
            'tokens': _tokenize(name_text),
            'origin': origin_label,
        })

    for aid in (asset_ids or []):
        _add_asset(ws.asset(aid, verify=True), 'workspace_asset')

    if media_dir:
        root = Path(media_dir).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f'Media directory does not exist: {root}')
        prev_root = ws.media_root
        try:
            ws.media_root = None
            for item in sorted(root.iterdir()):
                if not item.is_file() or item.name.startswith('.'):
                    continue
                ext = item.suffix.lower()
                if ext in VIDEO_EXTS:
                    _add_asset(ws.import_media(item), item.stem)
                elif ext in IMAGE_EXTS:
                    _add_asset(ws.import_image(item, duration=6.0, preset=preset, motion='zoom_in'), item.stem)
        finally:
            ws.media_root = prev_root

    return pool


def _score_local_candidate(entry, query_tokens, target_ratio, desired_dur, usage_counts):
    asset = entry['asset']
    overlap = len(entry['tokens'] & query_tokens)
    aspect = asset['width'] / max(1, asset['height'])
    ratio_diff = abs(aspect - target_ratio)
    orient_score = max(0.0, 1.5 - ratio_diff)
    dur_score = 1.0 if asset['duration'] >= desired_dur else (asset['duration'] / max(0.5, desired_dur))
    used = usage_counts.get(asset['id'], 0)
    # Strongly prefer unused clips so every scene looks visually distinct.
    repeat_penalty = used * 2.5
    return round(overlap * 3.0 + orient_score + dur_score - repeat_penalty, 3)


def _scene_clips_from_asset(asset, desired_dur, usage_index, scene, grade):
    """Build one or more clip entries covering desired_dur from asset without exceeding source bounds."""
    src_dur = float(asset['duration'])
    clips = []
    remaining = max(0.5, float(desired_dur))
    # Rotate starting offset across reuses so even repeated stock/local clips show different moments.
    offset = 0.0
    if src_dur > remaining + 0.5 and usage_index > 0:
        offset = min(src_dur - remaining, (usage_index * 1.7) % max(0.5, src_dur - remaining))
    while remaining > 0.08:
        avail = max(0.25, src_dur - offset)
        take = min(remaining, avail)
        if take < 0.15 and clips:
            break
        end_val = min(src_dur, round(offset + take, 3))
        start_val = min(offset, max(0.0, end_val - 0.1))
        entry = {
            'asset_id': asset['id'],
            'start': round(start_val, 3),
            'end': end_val,
            'speed': 1.0,
            'reason': f"{scene['scene_id']} ({scene['role']}): {scene['visual_query'][:120]}",
        }
        if grade and grade != 'none':
            entry['grade'] = grade
        if scene.get('motion') and scene['motion'] != 'none' and take >= 0.8:
            entry['motion'] = scene['motion']
        if scene.get('on_screen_text') and len(clips) == 0 and scene['role'] in ('hook', 'point', 'proof'):
            entry['title_overlay'] = scene['on_screen_text'][:90]
        clips.append(entry)
        remaining -= take
        offset = 0.0
    return clips


def source_visuals_for_storyboard(
    ws,
    storyboard,
    scene_timings,
    *,
    preset='reels',
    style='viral_reel',
    media_source='auto',
    media_dir=None,
    asset_ids=None,
    transition_overlap=0.0,
    grade='none',
    pexels_api_key=None,
    pixabay_api_key=None,
):
    """Source and sequence visual clips matched to every storyboard scene and exact narration duration."""
    if media_source not in MEDIA_SOURCES:
        raise ValueError(f'Media source must be one of {", ".join(MEDIA_SOURCES)}')
    if preset not in PRESETS:
        raise ValueError('Unsupported preset')

    w, h = PRESETS[preset]
    target_ratio = w / h
    orientation = 'portrait' if h > w else ('landscape' if w > h else 'square')
    palette = STYLE_PALETTES.get(style, STYLE_PALETTES['viral_reel'])

    local_pool = _index_local_pool(ws, media_dir, asset_ids, preset) if media_source in ('auto', 'local') else []
    usage_counts = {}
    used_stock_urls = set()

    all_clips = []
    provenance = []
    timing_map = {t['scene_id']: t for t in scene_timings}

    for idx, scene in enumerate(storyboard['scenes']):
        timing = timing_map.get(scene['scene_id'])
        base_dur = float(timing['duration']) if timing else float(scene['target_duration'])
        # Compensate for xfade overlap on joins so visual timeline aligns with full narration duration.
        desired_dur = round(base_dur + (transition_overlap if idx > 0 else 0.0), 3)
        query_tokens = _tokenize(f"{scene['visual_query']} {scene['on_screen_text']} {scene['role']}")

        chosen_asset = None
        source_kind = 'procedural'
        attribution = None
        match_score = None

        # 1. Local pool matching
        if local_pool and media_source in ('auto', 'local'):
            scored = [
                (_score_local_candidate(item, query_tokens, target_ratio, desired_dur, usage_counts), item)
                for item in local_pool
            ]
            scored.sort(key=lambda x: x[0], reverse=True)
            match_score, best_item = scored[0]
            chosen_asset = best_item['asset']
            source_kind = 'local'
            attribution = {'provider': 'local', 'name': chosen_asset.get('name')}

        # 2. Optional stock footage providers (explicitly requested)
        if chosen_asset is None and media_source in ('pexels', 'pixabay'):
            api_key = (
                (pexels_api_key or os.environ.get('PEXELS_API_KEY'))
                if media_source == 'pexels'
                else (pixabay_api_key or os.environ.get('PIXABAY_API_KEY'))
            )
            if not api_key:
                raise ValueError(f'{media_source} media source requires {media_source.upper()}_API_KEY')
            hits = (
                _search_pexels(scene['visual_query'], orientation, api_key)
                if media_source == 'pexels'
                else _search_pixabay(scene['visual_query'], orientation, api_key)
            )
            pick = next((h_item for h_item in hits if h_item['download_url'] not in used_stock_urls), hits[0] if hits else None)
            if pick is not None:
                used_stock_urls.add(pick['download_url'])
                chosen_asset = _download_stock_video(ws, pick['download_url'], f"{media_source}:{scene['scene_id']}")
                source_kind = media_source
                attribution = pick['attribution']

        # 3. Procedural styled motion scene card fallback (100% offline, zero external dependencies)
        if chosen_asset is None:
            bg, sec, acc = palette[idx % len(palette)]
            card_dur = max(1.0, min(60.0, desired_dur))
            # Keep body concise so it frames cleanly above burned captions.
            body_preview = ''
            if scene['role'] in ('hook', 'cta'):
                body_preview = scene['visual_query'].title()[:64]
            chosen_asset = ws.create_scene_card(
                heading=scene['on_screen_text'],
                body=body_preview,
                badge=scene['badge'],
                duration=card_dur,
                preset=preset,
                background=bg,
                secondary=sec,
                accent=acc,
            )
            source_kind = 'procedural_card'
            attribution = {'provider': 'reeltern_procedural', 'palette': [bg, sec, acc]}

        use_idx = usage_counts.get(chosen_asset['id'], 0)
        usage_counts[chosen_asset['id']] = use_idx + 1

        if source_kind == 'procedural_card':
            # Procedural cards already bake typography cleanly; skip duplicate lower-third overlay & dark grade.
            scene_for_clip = dict(scene)
            scene_for_clip['on_screen_text'] = ''
            clips = _scene_clips_from_asset(chosen_asset, desired_dur, 0, scene_for_clip, grade='none')
        else:
            clips = _scene_clips_from_asset(chosen_asset, desired_dur, use_idx, scene, grade=grade)

        all_clips.extend(clips)
        provenance.append({
            'scene_id': scene['scene_id'],
            'role': scene['role'],
            'visual_query': scene['visual_query'],
            'source_kind': source_kind,
            'asset_id': chosen_asset['id'],
            'desired_duration': desired_dur,
            'match_score': match_score,
            'attribution': attribution,
        })

    return {'clips': all_clips, 'provenance': provenance}
