"""Tests for Reeltern v0.8.0 Autonomous Autopilot, Self-Healing QA, Multi-Track Narration, and Local Web Studio."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from reeltern.autopilot import autopilot_produce, list_autopilot_runs, self_heal_job
from reeltern.director import audit_job_render
from reeltern.effects import build_captions_ass
from reeltern.media import ff, probe
from reeltern.render import Renderer
from reeltern.scriptwriter import create_storyboard
from reeltern.tts import synthesize_storyboard_narration
from reeltern.workspace import Workspace


def _make_dark_quiet_clip(folder: Path, name: str = 'dark_quiet.mp4', duration: float = 2.0) -> Path:
    out = folder / name
    ff([
        '-f', 'lavfi', '-i', f'color=c=#080808:s=320x180:r=30:d={duration}',
        '-f', 'lavfi', '-i', f'sine=frequency=440:sample_rate=48000:duration={duration}',
        '-af', 'volume=-34dB',
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(out),
    ], folder)
    return out


def _make_test_png(folder: Path, name: str = 'workspace_scene.png') -> Path:
    out = folder / name
    ff([
        '-f', 'lavfi', '-i', 'color=c=#1e40af:s=320x180:d=0.1',
        '-frames:v', '1', str(out),
    ], folder)
    return out


class AutopilotV8Tests(unittest.TestCase):
    def test_storyboard_offline_and_custom_script_with_pauses(self):
        sb = create_storyboard('Building autonomous local video pipelines', style='viral_reel', target_seconds=20, llm_provider='offline')
        self.assertEqual(sb['provider'], 'offline')
        self.assertGreaterEqual(len(sb['scenes']), 3)
        self.assertIn('tiktok', sb['social'])
        self.assertIn('youtube_shorts', sb['social'])
        self.assertTrue(all(s['visual_query'] for s in sb['scenes']))

        custom = (
            'First, stop fighting slow cloud timelines. [pause:0.4] Keep every cut local.\n\n'
            'Second, let closed-loop QA verify exposure and loudness automatically.\n\n'
            'Try Reeltern Autopilot on your very next project.'
        )
        sb_custom = create_storyboard('Local NLE', script=custom, style='cinematic', llm_provider='offline')
        self.assertEqual(sb_custom['provider'], 'user_script')
        self.assertEqual(len(sb_custom['scenes']), 3)
        self.assertEqual(sb_custom['scenes'][0]['role'], 'hook')
        self.assertEqual(sb_custom['scenes'][-1]['role'], 'cta')

    def test_tts_synthesis_and_word_timed_kinetic_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp) / 'ws')
            sb = create_storyboard(
                'Word sync check',
                script='Hello world [pause:0.3] this stays perfectly aligned.\n\nSecond scene cuts right on cue.',
                llm_provider='offline',
            )
            narr = synthesize_storyboard_narration(ws, sb, engine='synth')
            self.assertEqual(narr['engine'], 'synth')
            self.assertGreater(narr['total_duration'], 2.0)
            self.assertEqual(len(narr['scene_timings']), 2)
            self.assertEqual(len(narr['transcript']['cues']), 2)
            self.assertTrue(narr['transcript']['cues'][0].get('words'))

            ass_text = build_captions_ass(720, 1280, narr['transcript']['cues'], style='kinetic')
            self.assertIn('Dialogue: 0,', ass_text)
            self.assertIn('Hello', ass_text)
            self.assertIn('aligned.', ass_text)

    def test_image_import_and_autopilot_end_to_end_with_local_media_and_multiformat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root / 'ws')
            media_dir = root / 'media'
            media_dir.mkdir()
            img_path = _make_test_png(media_dir, 'modern_workspace_focus.png')

            img_asset = ws.import_image(img_path, duration=2.0, preset='portrait', motion='zoom_in')
            self.assertEqual(img_asset['width'], 720)
            self.assertEqual(img_asset['height'], 1280)
            self.assertAlmostEqual(img_asset['duration'], 2.0, delta=0.15)

            result = autopilot_produce(
                ws,
                'Why local-first AI editors win',
                script='Local editors stay fast and reversible.\n\nClosed-loop QA checks every render.',
                director_style='viral_reel',
                formats=['portrait', 'square'],
                llm_provider='offline',
                voice_engine='synth',
                media_source='auto',
                media_dir=media_dir,
                ambient_music=True,
                render=True,
                preview=True,
                self_heal=True,
            )
            self.assertEqual(result['status'], 'complete')
            self.assertEqual(len(result['variants']), 2)
            for var in result['variants']:
                self.assertEqual(var['job']['status'], 'complete')
                out_file = Path(var['job']['output'])
                self.assertTrue(out_file.is_file())
                info = probe(out_file)
                self.assertTrue(info['audio'])
                self.assertGreaterEqual(var['audit']['quality_score'], 60)
                receipt = json.loads(Path(var['job']['receipt']).read_text(encoding='utf-8'))
                self.assertIn('dedicated voiceover narration track', receipt['verified'])
                self.assertIn('music bed (sidechain ducked)', receipt['verified'])
                self.assertIn('EBU R128 loudness normalization', receipt['verified'])

            runs = list_autopilot_runs(ws)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]['id'], result['id'])

    def test_closed_loop_self_healing_fixes_dark_quiet_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root / 'ws')
            clip_path = _make_dark_quiet_clip(root)
            asset = ws.import_media(clip_path)
            plan = ws.create_plan(
                [{'asset_id': asset['id'], 'start': 0.0, 'end': 1.8, 'speed': 1.0, 'reason': 'Raw dark quiet source'}],
                preset='landscape',
                normalize_audio=False,
                voice_cleanup=False,
            )
            renderer = Renderer(ws)
            try:
                job = renderer.submit(plan['id'], preview=True)
                done = renderer.wait(job['id'])
                self.assertEqual(done['status'], 'complete')
                initial_audit = audit_job_render(ws, renderer, done['id'])
                self.assertFalse(initial_audit['passed'])
                self.assertLess(initial_audit['quality_score'], 85)

                healed = self_heal_job(ws, renderer, done['id'], max_rounds=2, preview=True)
                self.assertTrue(healed['healed'])
                self.assertGreater(len(healed['rounds']), 1)
                self.assertNotEqual(healed['final_plan_id'], plan['id'])
                self.assertGreater(healed['final_audit']['quality_score'], initial_audit['quality_score'])
                repaired_plan = ws.plan(healed['final_plan_id'])
                self.assertTrue(repaired_plan.get('normalize_audio'))
            finally:
                renderer.close()

    def test_web_studio_rest_api_endpoints(self):
        import httpx
        from reeltern.web_server import create_web_app

        async def _exercise():
            with tempfile.TemporaryDirectory() as tmp:
                app = create_web_app(Path(tmp) / 'ws')
                transport = httpx.ASGITransport(app=app)
                try:
                    async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8787') as client:
                        r_html = await client.get('/')
                        self.assertEqual(r_html.status_code, 200)
                        self.assertIn('Reeltern Autopilot Studio', r_html.text)

                        r_health = await client.get('/api/health')
                        self.assertEqual(r_health.status_code, 200)
                        self.assertTrue(r_health.json()['ok'])

                        r_sb = await client.post('/api/storyboard', json={
                            'topic': 'Fast local video workflow',
                            'llm_provider': 'offline',
                            'target_seconds': 15,
                        })
                        self.assertEqual(r_sb.status_code, 200)
                        self.assertGreaterEqual(len(r_sb.json()['scenes']), 3)

                        r_auto = await client.post('/api/autopilot', json={
                            'topic': 'Web API render check',
                            'script': 'Short web studio test clip.\n\nEverything stays local and verified.',
                            'director_style': 'tutorial',
                            'preset': 'landscape',
                            'llm_provider': 'offline',
                            'voice_engine': 'synth',
                            'media_source': 'procedural',
                            'preview': True,
                            'self_heal': True,
                        })
                        self.assertEqual(r_auto.status_code, 202)
                        task_id = r_auto.json()['task_id']
                        state = None
                        for _ in range(180):
                            poll = await client.get(f'/api/tasks/{task_id}')
                            state = poll.json()
                            if state['status'] in ('complete', 'failed'):
                                break
                            time.sleep(0.1)
                        self.assertEqual(state['status'], 'complete', state)
                        job_id = state['result']['primary']['job']['id']
                        r_vid = await client.get(f'/api/jobs/{job_id}/video')
                        self.assertEqual(r_vid.status_code, 200)
                        self.assertEqual(r_vid.headers['content-type'], 'video/mp4')
                        r_sheet = await client.get(f'/api/jobs/{job_id}/contact-sheet')
                        self.assertEqual(r_sheet.status_code, 200)
                        self.assertTrue(r_sheet.content.startswith(b'\x89PNG'))
                finally:
                    app.state.renderer.close()

        import asyncio
        asyncio.run(_exercise())


if __name__ == '__main__':
    unittest.main()
