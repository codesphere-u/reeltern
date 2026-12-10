"""Unified, zero-dependency LLM provider adapter for Reeltern autonomous storyboarding."""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

LLM_PROVIDERS = ('auto', 'offline', 'ollama', 'openai', 'anthropic', 'gemini')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Redirects are disabled for LLM requests')


def _safe_url(url, *, loopback_only=False):
    parsed = urllib.parse.urlsplit(str(url).strip())
    if loopback_only:
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('Local Ollama URL must use an HTTP loopback address')
    else:
        if parsed.scheme not in ('https', 'http') or not parsed.hostname:
            raise ValueError('LLM base URL must be a valid HTTP(S) URL')
        if parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('Non-loopback LLM endpoints must use HTTPS')
    if parsed.username or parsed.password:
        raise ValueError('URL credentials are not allowed in endpoint URLs')
    return parsed


def _post_json(url, payload, headers=None, timeout=90, loopback_only=False):
    _safe_url(url, loopback_only=loopback_only)
    req_headers = {'Content-Type': 'application/json', **(headers or {})}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers=req_headers,
        method='POST',
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(2_097_153)
    except urllib.error.HTTPError as exc:
        body = ''
        try:
            body = exc.read(500).decode('utf-8', errors='replace')
        except Exception:
            pass
        raise RuntimeError(f'LLM request failed ({exc.code}): {body or exc.reason}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'LLM request could not reach endpoint: {exc.reason}') from exc
    if len(raw) > 2_097_152:
        raise ValueError('LLM response exceeded 2 MiB limit')
    return json.loads(raw.decode('utf-8'))


def extract_json_object(text):
    """Extract a single complete JSON object from raw LLM output, stripping markdown fences."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Empty LLM response')
    cleaned = text.strip()
    if cleaned.startswith('```'):
        cleaned = re.sub(r'^```[a-zA-Z0-9_-]*\s*', '', cleaned)
        cleaned = re.sub(r'\s*```$', '', cleaned).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != '{':
            continue
        try:
            obj, _ = decoder.raw_decode(cleaned[idx:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    raise ValueError('LLM output did not contain a valid JSON object')


def detect_available_provider():
    """Return the first explicitly configured cloud/local provider, or 'offline'."""
    if os.environ.get('REELTERN_LLM_API_KEY') or os.environ.get('OPENAI_API_KEY'):
        return 'openai'
    if os.environ.get('ANTHROPIC_API_KEY'):
        return 'anthropic'
    if os.environ.get('GEMINI_API_KEY'):
        return 'gemini'
    if os.environ.get('REELTERN_OLLAMA_MODEL'):
        return 'ollama'
    return 'offline'


def complete_json(
    system_prompt,
    user_prompt,
    *,
    provider='auto',
    model=None,
    api_key=None,
    base_url=None,
    timeout=90,
):
    """Call a configured LLM provider and return a parsed JSON object (or None for offline)."""
    if provider not in LLM_PROVIDERS:
        raise ValueError(f'LLM provider must be one of {", ".join(LLM_PROVIDERS)}')
    chosen = detect_available_provider() if provider == 'auto' else provider
    if chosen == 'offline':
        return None

    if chosen == 'ollama':
        url_root = (base_url or os.environ.get('REELTERN_OLLAMA_URL') or 'http://127.0.0.1:11434').rstrip('/')
        mdl = model or os.environ.get('REELTERN_OLLAMA_MODEL') or 'llama3.2'
        data = _post_json(
            f'{url_root}/api/chat',
            {
                'model': mdl,
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': user_prompt},
                ],
                'stream': False,
                'format': 'json',
                'options': {'temperature': 0.3, 'num_predict': 3072},
            },
            timeout=timeout,
            loopback_only=True,
        )
        content = (data.get('message') or {}).get('content', '')
        return extract_json_object(content)

    if chosen == 'openai':
        root = (base_url or os.environ.get('REELTERN_LLM_BASE_URL') or os.environ.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1').rstrip('/')
        key = api_key or os.environ.get('REELTERN_LLM_API_KEY') or os.environ.get('OPENAI_API_KEY') or ''
        mdl = model or os.environ.get('REELTERN_LLM_MODEL') or 'gpt-4o-mini'
        headers = {'Authorization': f'Bearer {key}'} if key else {}
        data = _post_json(
            f'{root}/chat/completions',
            {
                'model': mdl,
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': user_prompt},
                ],
                'temperature': 0.4,
                'response_format': {'type': 'json_object'},
            },
            headers=headers,
            timeout=timeout,
        )
        choices = data.get('choices') or []
        content = ((choices[0].get('message') or {}).get('content', '')) if choices else ''
        return extract_json_object(content)

    if chosen == 'anthropic':
        root = (base_url or 'https://api.anthropic.com/v1').rstrip('/')
        key = api_key or os.environ.get('ANTHROPIC_API_KEY') or ''
        if not key:
            raise ValueError('Anthropic provider requires ANTHROPIC_API_KEY')
        mdl = model or os.environ.get('REELTERN_LLM_MODEL') or 'claude-3-5-sonnet-latest'
        data = _post_json(
            f'{root}/messages',
            {
                'model': mdl,
                'max_tokens': 2048,
                'system': system_prompt,
                'messages': [{'role': 'user', 'content': user_prompt}],
            },
            headers={'x-api-key': key, 'anthropic-version': '2023-06-01'},
            timeout=timeout,
        )
        blocks = data.get('content') or []
        text = ''.join(b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text')
        return extract_json_object(text)

    if chosen == 'gemini':
        key = api_key or os.environ.get('GEMINI_API_KEY') or ''
        if not key:
            raise ValueError('Gemini provider requires GEMINI_API_KEY')
        mdl = model or os.environ.get('REELTERN_LLM_MODEL') or 'gemini-2.5-flash'
        root = (base_url or 'https://generativelanguage.googleapis.com/v1beta').rstrip('/')
        url = f'{root}/models/{urllib.parse.quote(mdl, safe="")}:generateContent'
        data = _post_json(
            url,
            {
                'system_instruction': {'parts': [{'text': system_prompt}]},
                'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
                'generationConfig': {'temperature': 0.4, 'responseMimeType': 'application/json'},
            },
            headers={'x-goog-api-key': key},
            timeout=timeout,
        )
        candidates = data.get('candidates') or []
        parts = ((candidates[0].get('content') or {}).get('parts') or []) if candidates else []
        text = ''.join(p.get('text', '') for p in parts if isinstance(p, dict))
        return extract_json_object(text)

    raise ValueError(f'Unsupported LLM provider: {chosen}')
