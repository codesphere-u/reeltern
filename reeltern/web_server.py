"""Local loopback Web Studio and JSON REST API for Reeltern Autopilot & Workspace."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
import threading
import time
import uuid

from .autopilot import autopilot_produce, get_autopilot_run, list_autopilot_runs, self_heal_job
from .director import DIRECTOR_STYLES
from .llm_providers import LLM_PROVIDERS, detect_available_provider
from .render import Renderer
from .scriptwriter import create_storyboard
from .sourcing import MEDIA_SOURCES
from .tts import TTS_ENGINES, available_tts_engines
from .workspace import PRESETS, Workspace


_WEB_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Reeltern Studio — Autonomous Local Video Engine</title>
<style>
  :root {
    --bg: #090e1a;
    --surface: #111827;
    --surface-2: #172033;
    --border: #243047;
    --text: #e6edf7;
    --muted: #8fa3bf;
    --accent: #14b8a6;
    --accent-2: #38bdf8;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
    --radius: 10px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 14px 24px;
    border-bottom: 1px solid var(--border);
    background: #0c1324;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 16px; letter-spacing: 0.2px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--accent); display: inline-block; }
  .meta { color: var(--muted); font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  main {
    display: grid;
    grid-template-columns: 400px 1fr;
    gap: 20px;
    padding: 20px 24px;
    max-width: 1440px;
    margin: 0 auto;
  }
  @media (max-width: 980px) { main { grid-template-columns: 1fr; } }
  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 18px;
  }
  h2 { margin: 0 0 12px; font-size: 15px; font-weight: 600; color: #f8fafc; }
  h3 { margin: 16px 0 8px; font-size: 13px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px; }
  label { display: block; font-size: 12px; color: var(--muted); margin: 10px 0 4px; }
  input[type="text"], input[type="number"], textarea, select {
    width: 100%;
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 7px;
    color: var(--text);
    padding: 9px 11px;
    font: inherit;
    outline: none;
  }
  input:focus, textarea:focus, select:focus { border-color: var(--accent-2); }
  textarea { min-height: 76px; resize: vertical; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .checks { display: flex; gap: 14px; flex-wrap: wrap; margin: 12px 0; font-size: 13px; color: var(--text); }
  .checks label { display: inline-flex; align-items: center; gap: 6px; margin: 0; color: var(--text); cursor: pointer; }
  .actions { display: flex; gap: 10px; margin-top: 14px; }
  button {
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 9px 14px;
    font: 600 13px/1 inherit;
    cursor: pointer;
    background: var(--surface-2);
    color: var(--text);
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: #041312; }
  button.primary:disabled { opacity: 0.5; cursor: not-allowed; }
  button:hover:not(:disabled) { filter: brightness(1.08); }
  .status-bar {
    margin-top: 12px;
    padding: 10px 12px;
    border-radius: 7px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    font-size: 12px;
    color: var(--muted);
    min-height: 38px;
  }
  .workspace-grid { display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 18px; }
  @media (max-width: 1180px) { .workspace-grid { grid-template-columns: 1fr; } }
  video {
    width: 100%;
    max-height: 460px;
    background: #020617;
    border-radius: 8px;
    border: 1px solid var(--border);
  }
  .metrics {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin-top: 12px;
  }
  .metric {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 9px 10px;
  }
  .metric .k { font-size: 11px; color: var(--muted); }
  .metric .v { font-size: 16px; font-weight: 700; margin-top: 2px; font-variant-numeric: tabular-nums; }
  .scene-list, .run-list { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }
  .scene-card, .run-item {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 10px 12px;
  }
  .run-item { cursor: pointer; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .run-item:hover { border-color: var(--accent-2); }
  .tag {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 600;
    background: #1e293b;
    color: var(--accent-2);
    margin-right: 6px;
  }
  .sheet { width: 100%; border-radius: 7px; border: 1px solid var(--border); margin-top: 10px; display: none; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: var(--muted); }
  pre {
    background: #060a14;
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 10px;
    overflow: auto;
    font-size: 12px;
    color: #cbd5e1;
    margin: 6px 0 0;
  }
</style>
</head>
<body>
<header>
  <div class="brand"><span class="dot"></span>Reeltern Autopilot Studio</div>
  <div class="meta" id="healthMeta">Connecting to local engine...</div>
</header>
<main>
  <section class="panel">
    <h2>Create Autonomous Video</h2>
    <label for="topic">Topic or Brief</label>
    <input id="topic" type="text" placeholder="e.g. Why local-first AI tools are replacing slow cloud editors" />

    <label for="script">Optional Custom Script (leave blank to auto-write; supports [pause:0.5])</label>
    <textarea id="script" placeholder="Leave blank for automatic scene-by-scene scriptwriting..."></textarea>

    <div class="row">
      <div>
        <label for="style">Director Style</label>
        <select id="style">
          <option value="viral_reel">Viral Reel (9:16 Kinetic)</option>
          <option value="cinematic">Cinematic (16:9 Film)</option>
          <option value="tutorial">Tutorial (16:9 Crisp)</option>
          <option value="documentary">Documentary (Warm)</option>
          <option value="noir_trailer">Noir Trailer (High Contrast)</option>
        </select>
      </div>
      <div>
        <label for="preset">Output Format</label>
        <select id="preset">
          <option value="reels">Reels / Shorts (1080×1920)</option>
          <option value="fhd">Full HD (1920×1080)</option>
          <option value="portrait">Portrait (720×1280)</option>
          <option value="landscape">Landscape (1280×720)</option>
          <option value="square">Square (720×720)</option>
        </select>
      </div>
    </div>

    <div class="row">
      <div>
        <label for="seconds">Target Length (sec)</label>
        <input id="seconds" type="number" min="8" max="180" value="20" />
      </div>
      <div>
        <label for="voiceEngine">Voiceover Engine</label>
        <select id="voiceEngine">
          <option value="auto">Auto (Local Best)</option>
          <option value="macos_say">macOS Speech (Offline)</option>
          <option value="edge">Edge Neural TTS</option>
          <option value="openai">OpenAI TTS</option>
          <option value="synth">Offline Synth</option>
        </select>
      </div>
    </div>

    <div class="row">
      <div>
        <label for="llmProvider">Scriptwriter</label>
        <select id="llmProvider">
          <option value="auto">Auto (Configured or Offline)</option>
          <option value="offline">Offline Deterministic</option>
          <option value="ollama">Local Ollama</option>
          <option value="openai">OpenAI-Compatible</option>
          <option value="anthropic">Anthropic Claude</option>
          <option value="gemini">Google Gemini</option>
        </select>
      </div>
      <div>
        <label for="mediaSource">Visual Source</label>
        <select id="mediaSource">
          <option value="auto">Auto (Local or Motion Cards)</option>
          <option value="procedural">Procedural Motion Cards</option>
          <option value="local">Local Media Folder</option>
          <option value="pexels">Pexels Stock Video</option>
          <option value="pixabay">Pixabay Stock Video</option>
        </select>
      </div>
    </div>

    <label for="mediaDir">Optional Local Footage / Images Folder Path</label>
    <input id="mediaDir" type="text" placeholder="/path/to/local/clips (optional)" />

    <div class="checks">
      <label><input id="ambientMusic" type="checkbox" checked /> Sidechain-ducked Ambient BGM</label>
      <label><input id="selfHeal" type="checkbox" checked /> Closed-Loop QA Self-Healing</label>
      <label><input id="previewMode" type="checkbox" /> Fast Half-Res Preview</label>
    </div>

    <div class="actions">
      <button id="btnStoryboard" type="button">Preview Storyboard</button>
      <button id="btnProduce" class="primary" type="button">Autopilot Produce</button>
    </div>
    <div class="status-bar" id="statusBar">Ready. Every run saves an immutable, editable Reeltern plan and SHA-256 verification receipt.</div>

    <h3>Recent Autopilot Runs</h3>
    <div class="run-list" id="runList"></div>
  </section>

  <section class="panel">
    <div class="workspace-grid">
      <div>
        <h2>Monitor &amp; Closed-Loop QA</h2>
        <video id="player" controls playsinline></video>
        <div class="metrics">
          <div class="metric"><div class="k">QA Score</div><div class="v" id="mScore">—</div></div>
          <div class="metric"><div class="k">Loudness</div><div class="v" id="mLufs">—</div></div>
          <div class="metric"><div class="k">Exposure</div><div class="v" id="mLuma">—</div></div>
          <div class="metric"><div class="k">Self-Heal</div><div class="v" id="mHeal">—</div></div>
        </div>
        <img id="contactSheet" class="sheet" alt="Rendered contact sheet" />
        <h3>Social Copy Pack</h3>
        <pre id="socialOut">Run Preview Storyboard or Autopilot Produce to generate platform titles, hooks, and hashtags.</pre>
      </div>
      <div>
        <h2>Scene-by-Scene Storyboard</h2>
        <div class="mono" id="planMeta">No active plan yet.</div>
        <div class="scene-list" id="sceneList"></div>
      </div>
    </div>
  </section>
</main>
<script>
const $ = (id) => document.getElementById(id);

async function api(path, opts) {
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function renderStoryboard(sb) {
  const box = $('sceneList');
  box.innerHTML = '';
  (sb.scenes || []).forEach((s) => {
    const div = document.createElement('div');
    div.className = 'scene-card';
    div.innerHTML = `<div><span class="tag">${s.badge || s.role}</span><strong>${escapeHtml(s.on_screen_text || '')}</strong></div>
      <div style="margin-top:6px;color:#cbd5e1">${escapeHtml(s.narration || '')}</div>
      <div class="mono" style="margin-top:6px">Visual query: ${escapeHtml(s.visual_query || '')} · Motion: ${s.motion}</div>`;
    box.appendChild(div);
  });
  $('socialOut').textContent = JSON.stringify(sb.social || {}, null, 2);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function renderRun(run) {
  if (run.storyboard) renderStoryboard(run.storyboard);
  const primary = run.primary || (run.variants && run.variants[0]);
  if (!primary) return;
  const audit = primary.audit || {};
  const job = primary.job || {};
  $('planMeta').textContent = `Plan: ${(primary.final_plan_id || '').slice(0, 12)} · Format: ${primary.preset} · Elapsed: ${run.elapsed_seconds || 0}s`;
  $('mScore').textContent = audit.quality_score != null ? `${audit.quality_score}/100 (${audit.grade_letter})` : '—';
  $('mLufs').textContent = audit.lufs != null ? `${audit.lufs.toFixed(1)} LUFS` : '—';
  $('mLuma').textContent = audit.luma_avg != null ? audit.luma_avg.toFixed(2) : '—';
  const rounds = (primary.self_heal && primary.self_heal.rounds) ? primary.self_heal.rounds.length - 1 : 0;
  $('mHeal').textContent = rounds > 0 ? `${rounds} repair(s)` : (audit.passed ? 'Clean' : 'Checked');
  if (job.id && job.status === 'complete') {
    $('player').src = `/api/jobs/${job.id}/video?t=${Date.now()}`;
    const img = $('contactSheet');
    img.src = `/api/jobs/${job.id}/contact-sheet?t=${Date.now()}`;
    img.style.display = 'block';
  }
}

async function refreshRuns() {
  try {
    const data = await api('/api/runs');
    const list = $('runList');
    list.innerHTML = '';
    (data.runs || []).slice(0, 8).forEach((r) => {
      const el = document.createElement('div');
      el.className = 'run-item';
      el.innerHTML = `<div><strong>${escapeHtml((r.topic || 'Untitled').slice(0, 40))}</strong><div class="mono">${r.director_style} · ${r.status}</div></div>
        <span class="tag">${r.quality_score != null ? r.quality_score + '/100' : r.status}</span>`;
      el.onclick = async () => {
        const full = await api(`/api/runs/${r.id}`);
        renderRun(full);
        $('statusBar').textContent = `Loaded run ${r.id.slice(0, 10)} (${r.status}).`;
      };
      list.appendChild(el);
    });
  } catch (e) {}
}

function formPayload() {
  return {
    topic: $('topic').value.trim(),
    script: $('script').value.trim(),
    director_style: $('style').value,
    preset: $('preset').value,
    target_seconds: Number($('seconds').value || 20),
    voice_engine: $('voiceEngine').value,
    llm_provider: $('llmProvider').value,
    media_source: $('mediaSource').value,
    media_dir: $('mediaDir').value.trim() || null,
    ambient_music: $('ambientMusic').checked,
    self_heal: $('selfHeal').checked,
    preview: $('previewMode').checked,
  };
}

$('btnStoryboard').onclick = async () => {
  const payload = formPayload();
  if (!payload.topic) { $('statusBar').textContent = 'Enter a topic first.'; return; }
  $('statusBar').textContent = 'Generating scene-by-scene storyboard...';
  try {
    const sb = await api('/api/storyboard', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    renderStoryboard(sb);
    $('statusBar').textContent = `Storyboard ready (${sb.scenes.length} scenes, ~${sb.estimated_duration}s, provider: ${sb.provider}).`;
  } catch (err) {
    $('statusBar').textContent = 'Error: ' + err.message;
  }
};

$('btnProduce').onclick = async () => {
  const payload = formPayload();
  if (!payload.topic) { $('statusBar').textContent = 'Enter a topic first.'; return; }
  $('btnProduce').disabled = true;
  $('statusBar').textContent = 'Launching autonomous pipeline (Storyboard → TTS → Visuals → Render → Self-Heal QA)...';
  try {
    const task = await api('/api/autopilot', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    const poll = async () => {
      const state = await api(`/api/tasks/${task.task_id}`);
      if (state.status === 'running' || state.status === 'queued') {
        $('statusBar').textContent = `Autopilot running (${Math.round(state.elapsed || 0)}s)...`;
        setTimeout(poll, 1200);
        return;
      }
      $('btnProduce').disabled = false;
      if (state.status === 'complete' && state.result) {
        renderRun(state.result);
        refreshRuns();
        $('statusBar').textContent = `Complete in ${state.result.elapsed_seconds}s. Verified MP4 and immutable plan ready.`;
      } else {
        $('statusBar').textContent = 'Failed: ' + (state.error || 'Unknown error');
      }
    };
    setTimeout(poll, 800);
  } catch (err) {
    $('btnProduce').disabled = false;
    $('statusBar').textContent = 'Error: ' + err.message;
  }
};

(async () => {
  try {
    const h = await api('/api/health');
    $('healthMeta').textContent = `Local Engine Ready · LLM: ${h.detected_llm} · TTS: ${Object.entries(h.tts_engines).filter(([,v])=>v).map(([k])=>k).join(', ')}`;
    refreshRuns();
  } catch (e) {
    $('healthMeta').textContent = 'Failed to connect to local server';
  }
})();
</script>
</body>
</html>
"""


def create_web_app(workspace, media_root=None):
    """Create the Starlette ASGI app exposing the local Reeltern Web Studio and JSON REST API."""
    from starlette.applications import Starlette
    from starlette.responses import FileResponse, HTMLResponse, JSONResponse
    from starlette.routing import Route

    ws = Workspace(workspace, media_root=media_root)
    renderer = Renderer(ws)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='reeltern-web')
    tasks_lock = threading.RLock()
    tasks = {}

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            pool.shutdown(wait=False)
            renderer.close()

    async def index(_request):
        return HTMLResponse(_WEB_HTML)

    async def health(_request):
        return JSONResponse({
            'ok': True,
            'workspace': str(ws.root),
            'detected_llm': detect_available_provider(),
            'tts_engines': available_tts_engines(),
        })

    async def capabilities(_request):
        return JSONResponse({
            'director_styles': list(DIRECTOR_STYLES),
            'presets': list(PRESETS),
            'llm_providers': list(LLM_PROVIDERS),
            'tts_engines': list(TTS_ENGINES),
            'media_sources': list(MEDIA_SOURCES),
        })

    async def post_storyboard(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(
                create_storyboard,
                body.get('topic', ''),
                script=body.get('script', ''),
                style=body.get('director_style', 'viral_reel'),
                target_seconds=body.get('target_seconds', 25.0),
                language=body.get('language', 'en'),
                llm_provider=body.get('llm_provider', 'auto'),
                llm_model=body.get('llm_model'),
            )
            return JSONResponse(result)
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)

    def _run_autopilot_task(task_id, body):
        with tasks_lock:
            tasks[task_id]['status'] = 'running'
        try:
            result = autopilot_produce(
                ws,
                body.get('topic', ''),
                script=body.get('script', ''),
                director_style=body.get('director_style', 'viral_reel'),
                preset=body.get('preset'),
                formats=body.get('formats'),
                target_seconds=body.get('target_seconds', 25.0),
                language=body.get('language', 'en'),
                llm_provider=body.get('llm_provider', 'auto'),
                llm_model=body.get('llm_model'),
                voice_engine=body.get('voice_engine', 'auto'),
                voice=body.get('voice', ''),
                voice_rate=body.get('voice_rate', 1.0),
                media_source=body.get('media_source', 'auto'),
                media_dir=body.get('media_dir'),
                asset_ids=body.get('asset_ids'),
                music_asset_id=body.get('music_asset_id'),
                ambient_music=bool(body.get('ambient_music', True)),
                render=bool(body.get('render', True)),
                preview=bool(body.get('preview', False)),
                self_heal=bool(body.get('self_heal', True)),
                max_repair_rounds=int(body.get('max_repair_rounds', 2)),
                renderer=renderer,
            )
            with tasks_lock:
                tasks[task_id].update(status='complete', result=result, finished_at=time.time())
        except Exception as exc:
            with tasks_lock:
                tasks[task_id].update(status='failed', error=str(exc), finished_at=time.time())

    async def post_autopilot(request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or not str(body.get('topic', '')).strip():
                return JSONResponse({'error': 'topic is required'}, status_code=400)
            task_id = uuid.uuid4().hex
            with tasks_lock:
                tasks[task_id] = {'task_id': task_id, 'status': 'queued', 'created_at': time.time()}
            pool.submit(_run_autopilot_task, task_id, body)
            return JSONResponse({'task_id': task_id, 'status': 'queued'}, status_code=202)
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)

    async def get_task(request):
        task_id = request.path_params['task_id']
        with tasks_lock:
            entry = tasks.get(task_id)
            if not entry:
                return JSONResponse({'error': 'Task not found'}, status_code=404)
            out = dict(entry)
            out['elapsed'] = round((out.get('finished_at') or time.time()) - out['created_at'], 2)
        return JSONResponse(out)

    async def api_runs(request):
        limit = int(request.query_params.get('limit', '20'))
        return JSONResponse({'runs': list_autopilot_runs(ws, limit=limit)})

    async def api_run_detail(request):
        try:
            return JSONResponse(get_autopilot_run(ws, request.path_params['run_id']))
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=404)

    async def api_plans(_request):
        return JSONResponse({'plans': ws.plans()})

    async def api_jobs(_request):
        files = sorted((ws.root / 'jobs').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        return JSONResponse({'jobs': [ws.read('jobs', p.stem) for p in files[:30]]})

    async def api_self_heal(request):
        job_id = request.path_params['job_id']
        try:
            result = await asyncio.to_thread(self_heal_job, ws, renderer, job_id)
            return JSONResponse(result)
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)

    async def api_job_video(request):
        try:
            state = renderer.status(request.path_params['job_id'])
            out = Path(state.get('output', ''))
            if not out.is_file() or not out.resolve().is_relative_to(ws.root):
                return JSONResponse({'error': 'Rendered video not available'}, status_code=404)
            return FileResponse(out, media_type='video/mp4')
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=404)

    async def api_job_sheet(request):
        try:
            job_id = request.path_params['job_id']
            sheet = ws.root / 'jobs' / job_id / 'audit' / 'render_contact_sheet.png'
            if not sheet.is_file() or not sheet.resolve().is_relative_to(ws.root):
                return JSONResponse({'error': 'Contact sheet not available'}, status_code=404)
            return FileResponse(sheet, media_type='image/png')
        except Exception as exc:
            return JSONResponse({'error': str(exc)}, status_code=404)

    app = Starlette(
        routes=[
            Route('/', index),
            Route('/api/health', health),
            Route('/api/capabilities', capabilities),
            Route('/api/storyboard', post_storyboard, methods=['POST']),
            Route('/api/autopilot', post_autopilot, methods=['POST']),
            Route('/api/tasks/{task_id}', get_task),
            Route('/api/runs', api_runs),
            Route('/api/runs/{run_id}', api_run_detail),
            Route('/api/plans', api_plans),
            Route('/api/jobs', api_jobs),
            Route('/api/jobs/{job_id}/self-heal', api_self_heal, methods=['POST']),
            Route('/api/jobs/{job_id}/video', api_job_video),
            Route('/api/jobs/{job_id}/contact-sheet', api_job_sheet),
        ],
        lifespan=lifespan,
    )
    app.state.workspace = ws
    app.state.renderer = renderer
    return app


def serve_web(workspace, *, host='127.0.0.1', port=8787, media_root=None):
    """Run the local Reeltern Web Studio & REST API on loopback."""
    import uvicorn
    if host not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('Reeltern Web Studio binds to loopback (127.0.0.1/localhost) only for local safety')
    app = create_web_app(workspace, media_root=media_root)
    uvicorn.run(app, host=host, port=int(port), log_level='info')
