"""Autonomous scene-by-scene storyboarder, script parser, and social copy pack generator."""
import json
import re
from .director import DIRECTOR_STYLES
from .llm_providers import LLM_PROVIDERS, complete_json, detect_available_provider
from .media import number

SCENE_ROLES = ('hook', 'point', 'proof', 'example', 'cta')
SOCIAL_PLATFORMS = ('tiktok', 'youtube_shorts', 'instagram_reels', 'youtube', 'linkedin')
_STOPWORDS = {
    'the', 'and', 'for', 'with', 'that', 'this', 'from', 'into', 'your', 'about',
    'what', 'when', 'where', 'which', 'how', 'why', 'are', 'was', 'were', 'will',
    'can', 'you', 'our', 'their', 'have', 'has', 'had', 'not', 'but', 'all', 'one',
    'two', 'three', 'more', 'most', 'very', 'just', 'make', 'made', 'using', 'used',
}
_PAUSE_RE = re.compile(r'\[pause(?::(\d+(?:\.\d+)?))?\]', re.IGNORECASE)


def strip_pause_tags(text):
    return ' '.join(_PAUSE_RE.sub(' ', str(text or '')).split())


def _keywords_from_text(text, limit=4):
    tokens = re.findall(r'[A-Za-z0-9]{3,}', strip_pause_tags(text).lower())
    seen = []
    for tok in tokens:
        if tok not in _STOPWORDS and tok not in seen:
            seen.append(tok)
        if len(seen) >= limit:
            break
    return seen


def _clean_hashtag(word):
    cleaned = re.sub(r'[^A-Za-z0-9]', '', str(word or ''))
    return f'#{cleaned}' if cleaned else ''


def _estimate_duration(narration, min_sec=2.2, max_sec=14.0):
    words = len(strip_pause_tags(narration).split())
    pause_sum = sum(float(m.group(1) or 0.4) for m in _PAUSE_RE.finditer(str(narration or '')))
    est = words / 2.55 + pause_sum + 0.35
    return round(max(min_sec, min(max_sec, est)), 2)


def _split_script_into_scenes(script, topic, target_seconds, style):
    """Turn a user-supplied narration script into structured visual storyboard scenes."""
    clean = str(script or '').strip()
    if not clean:
        raise ValueError('Script cannot be empty')
    # Prefer explicit paragraph breaks; fall back to sentence grouping.
    raw_chunks = [p.strip() for p in re.split(r'\n\s*\n+', clean) if p.strip()]
    if len(raw_chunks) == 1:
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', raw_chunks[0]) if s.strip()]
        if len(sentences) >= 2:
            raw_chunks = []
            buf = []
            for s in sentences:
                buf.append(s)
                if len(' '.join(buf).split()) >= 11:
                    raw_chunks.append(' '.join(buf))
                    buf = []
            if buf:
                if raw_chunks and len(' '.join(buf).split()) < 5:
                    raw_chunks[-1] = raw_chunks[-1] + ' ' + ' '.join(buf)
                else:
                    raw_chunks.append(' '.join(buf))
    raw_chunks = raw_chunks[:12]

    profile = DIRECTOR_STYLES[style]
    motions = profile['motion_cycle']
    topic_kws = _keywords_from_text(topic or clean, limit=3)
    scenes = []
    n = len(raw_chunks)
    for idx, chunk in enumerate(raw_chunks):
        role = 'hook' if idx == 0 else ('cta' if idx == n - 1 and n >= 3 else ('proof' if idx == n - 2 and n >= 4 else 'point'))
        kws = _keywords_from_text(chunk, limit=3) or topic_kws or ['cinematic', 'scene']
        plain = strip_pause_tags(chunk)
        headline_words = plain.split()[:7]
        headline = ' '.join(headline_words).rstrip(',;:')
        scenes.append({
            'scene_id': f's{idx + 1:02d}',
            'role': role,
            'badge': role.upper() if role in ('hook', 'cta') else f'SCENE {idx + 1:02d}',
            'narration': chunk,
            'visual_query': ' '.join(kws[:3]),
            'on_screen_text': headline[:80],
            'target_duration': _estimate_duration(chunk),
            'motion': motions[idx % len(motions)],
            'pause_after': 0.25 if idx < n - 1 else 0.35,
        })
    return scenes


def _offline_storyboard(topic, *, style='viral_reel', target_seconds=25.0, language='en'):
    """Deterministic zero-API-key storyboard generator producing tight, paced scenes."""
    clean_topic = ' '.join(str(topic or '').strip().split())
    if not clean_topic:
        raise ValueError('Topic must be non-empty')
    title = clean_topic[:76].rstrip('.!?')
    kws = _keywords_from_text(clean_topic, limit=4)
    kw_str = ' '.join(kws[:3]) if kws else clean_topic[:32]

    scene_count = max(3, min(6, round(target_seconds / 5.5)))
    templates = [
        (
            'hook',
            'THE HOOK',
            f'Most people overlook what actually makes {title} work. Here is the real breakdown.',
            f'{kw_str} dramatic close up',
            title,
        ),
        (
            'point',
            'STEP 01',
            f'First, focus on the core signal behind {title} instead of chasing noise and guesswork.',
            f'{kw_str} workflow focus',
            'Focus On The Core Signal',
        ),
        (
            'proof',
            'STEP 02',
            f'Second, turn {title} into a repeatable system with fast feedback loops you can measure.',
            f'{kw_str} analytics progress',
            'Build A Repeatable System',
        ),
        (
            'example',
            'IN ACTION',
            f'When every stage stays structured and verifiable, small daily improvements compound quickly.',
            f'{kw_str} modern workspace',
            'Verify And Compound Results',
        ),
        (
            'point',
            'KEY LEVER',
            f'Keep the workflow simple, automate the repetitive friction, and review the final craft.',
            f'{kw_str} studio production',
            'Automate Friction, Keep Craft',
        ),
        (
            'cta',
            'TAKEAWAY',
            f'Apply this framework to {title} today and watch the difference on your very next run.',
            f'{kw_str} success horizon',
            'Start Your Next Run Today',
        ),
    ]
    if scene_count == 3:
        picked = [templates[0], templates[2], templates[-1]]
    elif scene_count == 4:
        picked = [templates[0], templates[1], templates[2], templates[-1]]
    elif scene_count == 5:
        picked = [templates[0], templates[1], templates[2], templates[3], templates[-1]]
    else:
        picked = templates

    profile = DIRECTOR_STYLES[style]
    motions = profile['motion_cycle']
    scenes = []
    for idx, (role, badge, narration, query, on_screen) in enumerate(picked):
        scenes.append({
            'scene_id': f's{idx + 1:02d}',
            'role': role,
            'badge': badge,
            'narration': narration,
            'visual_query': query.strip()[:80],
            'on_screen_text': on_screen[:80],
            'target_duration': _estimate_duration(narration),
            'motion': motions[idx % len(motions)],
            'pause_after': 0.25 if idx < len(picked) - 1 else 0.35,
        })

    return {
        'title': title,
        'hook': picked[0][2],
        'language': language or 'en',
        'style': style,
        'provider': 'offline',
        'scenes': scenes,
    }


def _validate_storyboard(raw, *, fallback_topic, style, language, provider_label):
    if not isinstance(raw, dict):
        raise ValueError('Storyboard payload must be a JSON object')
    raw_scenes = raw.get('scenes')
    if not isinstance(raw_scenes, list) or not 1 <= len(raw_scenes) <= 16:
        raise ValueError('Storyboard must contain 1–16 scenes')
    profile = DIRECTOR_STYLES[style]
    motions = profile['motion_cycle']
    title = str(raw.get('title') or fallback_topic).strip()[:100]
    hook = str(raw.get('hook') or '').strip()[:240]
    scenes = []
    for idx, item in enumerate(raw_scenes):
        if not isinstance(item, dict):
            raise ValueError(f'Scene {idx + 1} must be an object')
        narration = str(item.get('narration') or '').strip()
        if not narration or len(narration) > 1200:
            raise ValueError(f'Scene {idx + 1} narration must be 1–1200 characters')
        role = str(item.get('role') or ('hook' if idx == 0 else 'point')).lower()
        if role not in SCENE_ROLES:
            role = 'point'
        visual_query = str(item.get('visual_query') or '').strip()[:100]
        if not visual_query:
            kws = _keywords_from_text(narration, limit=3) or _keywords_from_text(title, limit=3) or ['cinematic']
            visual_query = ' '.join(kws)
        on_screen = str(item.get('on_screen_text') or '').strip()[:90]
        if not on_screen:
            on_screen = ' '.join(strip_pause_tags(narration).split()[:6])[:80]
        badge = str(item.get('badge') or (role.upper() if role in ('hook', 'cta') else f'SCENE {idx + 1:02d}')).strip()[:32]
        motion = str(item.get('motion') or motions[idx % len(motions)]).strip()
        if motion not in ('none', 'zoom_in', 'zoom_out', 'pan_left', 'pan_right'):
            motion = motions[idx % len(motions)]
        pause_after = float(item.get('pause_after', 0.25 if idx < len(raw_scenes) - 1 else 0.35))
        pause_after = max(0.0, min(2.0, pause_after))
        scenes.append({
            'scene_id': f's{idx + 1:02d}',
            'role': role,
            'badge': badge,
            'narration': narration,
            'visual_query': visual_query,
            'on_screen_text': on_screen,
            'target_duration': _estimate_duration(narration),
            'motion': motion,
            'pause_after': round(pause_after, 2),
        })
    return {
        'title': title,
        'hook': hook or scenes[0]['narration'][:200],
        'language': language or 'en',
        'style': style,
        'provider': provider_label,
        'scenes': scenes,
    }


def generate_social_pack(storyboard, platforms=('tiktok', 'youtube_shorts', 'instagram_reels')):
    """Generate deterministic platform-ready titles, hooks, descriptions, and hashtags."""
    title = storyboard.get('title', 'Untitled Video')
    hook = strip_pause_tags(storyboard.get('hook', ''))
    full_script = ' '.join(strip_pause_tags(s['narration']) for s in storyboard.get('scenes', []))
    kws = _keywords_from_text(f'{title} {full_script}', limit=6)
    tags = [_clean_hashtag(w) for w in kws]
    tags = [t for t in tags if t][:5]
    if '#video' not in tags:
        tags.append('#shorts')

    pack = {}
    for plat in platforms:
        if plat not in SOCIAL_PLATFORMS:
            continue
        p_tags = list(tags)
        if plat == 'tiktok' and '#fyp' not in p_tags:
            p_tags.append('#fyp')
        elif plat == 'instagram_reels' and '#reels' not in p_tags:
            p_tags.append('#reels')
        elif plat == 'linkedin':
            p_tags = [t for t in p_tags if t not in ('#shorts', '#fyp', '#reels')][:4]
        pack[plat] = {
            'title': title[:90],
            'caption': f'{hook}\n\n{" ".join(p_tags)}'.strip()[:500],
            'hashtags': p_tags,
        }
    return pack


def create_storyboard(
    topic,
    *,
    script='',
    style='viral_reel',
    target_seconds=25.0,
    language='en',
    llm_provider='auto',
    llm_model=None,
    llm_api_key=None,
    llm_base_url=None,
    platforms=('tiktok', 'youtube_shorts', 'instagram_reels'),
):
    """Create a validated scene-by-scene storyboard + social copy pack from a topic or script."""
    if style not in DIRECTOR_STYLES:
        raise ValueError(f'Director style must be one of {", ".join(DIRECTOR_STYLES)}')
    if llm_provider not in LLM_PROVIDERS:
        raise ValueError(f'LLM provider must be one of {", ".join(LLM_PROVIDERS)}')
    target_seconds = number(target_seconds, 'target_seconds', 5.0, 600.0)
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 500:
        raise ValueError('Topic must be 1–500 characters')
    if not isinstance(script, str) or len(script) > 12000:
        raise ValueError('Script must be text of at most 12000 characters')

    if script.strip():
        scenes = _split_script_into_scenes(script.strip(), topic.strip(), target_seconds, style)
        sb = {
            'title': topic.strip()[:100],
            'hook': strip_pause_tags(scenes[0]['narration'])[:200],
            'language': language or 'en',
            'style': style,
            'provider': 'user_script',
            'scenes': scenes,
        }
        sb['full_script'] = '\n\n'.join(s['narration'] for s in sb['scenes'])
        sb['estimated_duration'] = round(sum(s['target_duration'] + s['pause_after'] for s in sb['scenes']), 2)
        sb['social'] = generate_social_pack(sb, platforms=platforms)
        return sb

    resolved = detect_available_provider() if llm_provider == 'auto' else llm_provider
    sb = None
    fallback_note = None
    if resolved != 'offline':
        scene_count = max(3, min(8, round(target_seconds / 5.0)))
        sys_prompt = (
            'You are a world-class video director and scriptwriter. '
            'Return strictly valid JSON with shape: '
            '{"title": str, "hook": str, "scenes": [{"role": "hook"|"point"|"proof"|"example"|"cta", '
            '"badge": str, "narration": str, "visual_query": str, "on_screen_text": str, "motion": "zoom_in"|"zoom_out"|"pan_left"|"pan_right"|"none"}]}. '
            'Write punchy, spoken-word narration without markdown or stage directions. '
            'Each visual_query must be 2-4 concrete English stock-video keywords describing the exact visual for that beat.'
        )
        usr_prompt = json.dumps({
            'topic': topic.strip(),
            'director_style': style,
            'target_seconds': target_seconds,
            'scene_count': scene_count,
            'language': language or 'en',
        }, ensure_ascii=False)
        try:
            raw = complete_json(
                sys_prompt,
                usr_prompt,
                provider=resolved,
                model=llm_model,
                api_key=llm_api_key,
                base_url=llm_base_url,
            )
            if raw is not None:
                sb = _validate_storyboard(
                    raw,
                    fallback_topic=topic.strip(),
                    style=style,
                    language=language or 'en',
                    provider_label=resolved,
                )
        except Exception as exc:
            if llm_provider != 'auto':
                raise
            fallback_note = f'LLM provider {resolved} unavailable ({exc}); fell back to offline storyboarder.'

    if sb is None:
        sb = _offline_storyboard(topic.strip(), style=style, target_seconds=target_seconds, language=language or 'en')
        if fallback_note:
            sb['fallback_note'] = fallback_note

    sb['full_script'] = '\n\n'.join(s['narration'] for s in sb['scenes'])
    sb['estimated_duration'] = round(sum(s['target_duration'] + s['pause_after'] for s in sb['scenes']), 2)
    sb['social'] = generate_social_pack(sb, platforms=platforms)
    return sb
