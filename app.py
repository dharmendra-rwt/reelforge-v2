"""
ReelForge — Flask Backend v2.0  (app.py)
"""

import os
import uuid
import threading
import traceback
from pathlib import Path
from flask import (Flask, request, jsonify, send_from_directory,
                   render_template)

from reelforge_editor_1 import (
    parse_tutorial,
    get_default_settings,
    edit_video,
    generate_hook_suggestions,
    REELFORGE_TUTORIAL,
    _build_grade_lut,
    _apply_grade_lut,
)

app = Flask(__name__, template_folder='templates')
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024

UPLOAD_DIR = Path('uploads')
OUTPUT_DIR = Path('outputs')
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# Global jobs dict  { job_id: { ...state... } }
jobs: dict = {}


# ════════════════════════════════════════════════════════════════
#  HELPERS
# ════════════════════════════════════════════════════════════════

def estimate_render_seconds(video_path: str, settings: dict) -> int:
    try:
        from moviepy.editor import VideoFileClip as _VFC
        c   = _VFC(video_path)
        dur = c.duration
        c.close()
    except Exception:
        try:
            import moviepy as mp
            c   = mp.VideoFileClip(video_path)
            dur = c.duration
            c.close()
        except Exception:
            dur = 30.0

    profile   = settings.get('render_profile', 'balanced')
    is_fast   = profile == 'fast' or settings.get('preview_mode', False)
    mult      = 0.5 if is_fast else (2.0 if profile == 'balanced' else 3.0)
    effects   = sum([
        bool(settings.get('slowmo_enabled')),
        bool(settings.get('subtitles_enabled') and settings.get('subtitle_lines')),
        bool(settings.get('stat_enabled')),
        bool(settings.get('hook_enabled')),
        bool(settings.get('end_card_enabled')),
        bool(settings.get('handle_enabled')),
        bool(settings.get('dynamic_zoom') and not is_fast),
        bool(settings.get('scene_detection') and not is_fast),
        bool(settings.get('audio_enhanced') and not is_fast),
    ])
    return max(5, int(dur * mult * (1 + effects * 0.08)))


def _make_job_state(video_path: str) -> dict:
    """Fresh job state — never inherits previous job data."""
    return {
        'status':      'uploaded',
        'progress':    0,
        'step':        0,
        'message':     'Video uploaded. Ready to generate.',
        'steps':       [],
        'output_file': None,
        'video_path':  video_path,
        'settings':    None,
        'error':       None,
    }


# ════════════════════════════════════════════════════════════════
#  EDITING THREAD
# ════════════════════════════════════════════════════════════════

def run_edit_job(job_id: str, video_path: str,
                 settings: dict, output_path: str):
    def log(step, total, message):
        if job_id in jobs:
            jobs[job_id]['progress'] = int(step / total * 100)
            jobs[job_id]['step']     = step
            jobs[job_id]['message']  = message
            jobs[job_id]['steps'].append(message)

    try:
        jobs[job_id]['status'] = 'running'
        log(0, 8, '🔍 Analyzing video…')

        import builtins
        original_print = builtins.print
        step_map = {
            '[1/8]': (1, '📂 Loading video…'),
            '[2/8]': (2, '⏱ Applying slow motion…'),
            '[3/8]': (3, '🎨 Pre-rendering overlays…'),
            '[4/8]': (4, '🖼 Color grade + crop + overlays…'),
            '[5/8]': (5, '🎬 Building hook screen…'),
            '[6/8]': (6, '🏁 Adding end card…'),
            '[7/8]': (7, '🔗 Concatenating segments…'),
            '[8/8]': (8, '💾 Rendering & exporting…'),
        }

        def progress_print(*args, **kwargs):
            original_print(*args, **kwargs)
            msg = ' '.join(str(a) for a in args)
            for key, (n, label) in step_map.items():
                if key in msg:
                    log(n, 8, label)
                    break

        builtins.print = progress_print
        try:
            edit_video(video_path, settings, output_path)
        finally:
            builtins.print = original_print

        if job_id in jobs:
            jobs[job_id]['status']      = 'done'
            jobs[job_id]['progress']    = 100
            jobs[job_id]['message']     = '✅ Reel ready!'
            jobs[job_id]['output_file'] = os.path.basename(output_path)

    except Exception as e:
        if job_id in jobs:
            jobs[job_id]['status']  = 'error'
            jobs[job_id]['message'] = f'❌ Error: {str(e)}'
            jobs[job_id]['error']   = traceback.format_exc()


# ════════════════════════════════════════════════════════════════
#  ROUTES
# ════════════════════════════════════════════════════════════════

@app.route('/')
def index():
    return render_template('index.html')


# ── POST /upload ──────────────────────────────────────────────
@app.route('/upload', methods=['POST'])
def upload():
    if 'video' not in request.files:
        return jsonify({'error': 'No video file'}), 400
    f = request.files['video']
    if not f.filename:
        return jsonify({'error': 'Empty filename'}), 400

    job_id    = str(uuid.uuid4())[:8]
    ext       = Path(f.filename).suffix.lower() or '.mp4'
    filename  = f'video_{job_id}{ext}'
    save_path = UPLOAD_DIR / filename
    f.save(str(save_path))

    # BUG FIX: each upload creates a completely isolated job state
    jobs[job_id] = _make_job_state(str(save_path))
    return jsonify({'job_id': job_id, 'filename': filename})


# ── POST /generate ────────────────────────────────────────────
@app.route('/generate', methods=['POST'])
def generate():
    data      = request.get_json(force=True)
    job_id    = data.get('job_id')
    tutorial  = data.get('tutorial', '').strip()
    overrides = data.get('overrides', {})

    if not job_id or job_id not in jobs:
        return jsonify({'error': 'Invalid job_id'}), 400

    video_path = jobs[job_id]['video_path']
    settings   = parse_tutorial(tutorial) if tutorial else get_default_settings()

    # Apply UI overrides (effect toggles, render profile, font, etc.)
    ALLOWED_OVERRIDES = {
        'hook_enabled', 'hook_text', 'hook_duration',
        'handle', 'handle_enabled', 'handle_moving',
        'slowmo_enabled', 'slowmo_speed', 'slowmo_start',
        'subtitles_enabled', 'caption_style',
        'stat_enabled', 'stat_text', 'stat_shake',
        'end_card_enabled', 'end_card_text',
        'dynamic_zoom', 'scene_detection',
        'audio_enhanced', 'audio_normalize', 'audio_pitch_var',
        'render_profile', 'preview_mode', 'font_style',
        'brightness', 'contrast', 'saturation', 'warmth',
        'crop_zoom', 'tracking_mode',
    }
    for k, v in overrides.items():
        if k in ALLOWED_OVERRIDES:
            settings[k] = v

    # BUG FIX: reset progress/steps so old steps don't show
    jobs[job_id]['settings']    = settings
    jobs[job_id]['status']      = 'queued'
    jobs[job_id]['progress']    = 0
    jobs[job_id]['step']        = 0
    jobs[job_id]['output_file'] = None
    jobs[job_id]['error']       = None
    profile_label = {
        'fast':     'Fast 480p/15fps',
        'balanced': 'Balanced 1080p/30fps',
        'quality':  'Quality 1080p/30fps HQ',
    }.get(settings.get('render_profile', 'balanced'), 'Balanced')
    jobs[job_id]['steps']   = [f'✅ Tutorial parsed. Profile: {profile_label}. Starting…']
    jobs[job_id]['message'] = f'✅ Tutorial parsed — {profile_label}'

    output_path = str(OUTPUT_DIR / f'output_{job_id}.mp4')

    threading.Thread(
        target=run_edit_job,
        args=(job_id, video_path, settings, output_path),
        daemon=True
    ).start()

    return jsonify({
        'job_id':   job_id,
        'status':   'queued',
        'settings': {k: v for k, v in settings.items() if k != 'subtitle_lines'},
    })


# ── POST /regenerate ──────────────────────────────────────────
@app.route('/regenerate', methods=['POST'])
def regenerate():
    data              = request.get_json(force=True)
    job_id            = data.get('job_id')
    modified_settings = data.get('modified_settings', {})

    if not job_id or job_id not in jobs:
        return jsonify({'error': 'Invalid job_id'}), 400

    job        = jobs[job_id]
    video_path = job.get('video_path')

    if not video_path or not os.path.exists(video_path):
        return jsonify({'error': 'Original video not found. Please re-upload.'}), 400

    # Merge modifications on top of last known settings
    base = dict(job.get('settings') or get_default_settings())
    for k, v in modified_settings.items():
        base[k] = v

    jobs[job_id]['settings']    = base
    jobs[job_id]['status']      = 'queued'
    jobs[job_id]['progress']    = 0
    jobs[job_id]['step']        = 0
    jobs[job_id]['output_file'] = None
    jobs[job_id]['error']       = None
    jobs[job_id]['steps']       = ['🔧 Applying updated settings…', '🔄 Regenerating reel…']
    jobs[job_id]['message']     = '🔄 Regenerating with modified settings…'

    # New versioned output file
    output_path = str(OUTPUT_DIR / f'output_{job_id}_v{uuid.uuid4().hex[:4]}.mp4')

    threading.Thread(
        target=run_edit_job,
        args=(job_id, video_path, base, output_path),
        daemon=True
    ).start()

    changes = [f"{k}: {v}" for k, v in modified_settings.items()]
    return jsonify({
        'job_id':   job_id,
        'status':   'queued',
        'changes':  changes,
        'settings': {k: v for k, v in base.items() if k != 'subtitle_lines'},
    })


# ── POST /estimate ────────────────────────────────────────────
@app.route('/estimate', methods=['POST'])
def estimate():
    data      = request.get_json(force=True)
    job_id    = data.get('job_id')
    tutorial  = data.get('tutorial', '').strip()
    overrides = data.get('overrides', {})

    if not job_id or job_id not in jobs:
        return jsonify({'error': 'Invalid job_id'}), 400

    video_path = jobs[job_id]['video_path']
    settings   = parse_tutorial(tutorial) if tutorial else get_default_settings()
    for k, v in overrides.items():
        settings[k] = v

    secs    = estimate_render_seconds(video_path, settings)
    profile = settings.get('render_profile', 'balanced')
    is_fast = profile == 'fast' or settings.get('preview_mode', False)
    label   = f"~{secs}s" if secs < 60 else f"~{secs//60}m {secs%60}s"
    tips    = []
    if not is_fast:
        tips.append('Switch to Fast profile to reduce time by ~70%')
    return jsonify({'estimate_seconds': secs, 'estimate_label': label,
                    'profile': profile, 'tips': tips})


# ── GET /status/<job_id> ──────────────────────────────────────
@app.route('/status/<job_id>')
def status(job_id):
    if job_id not in jobs:
        return jsonify({'error': 'Unknown job_id'}), 404
    j = jobs[job_id]
    return jsonify({
        'status':      j['status'],
        'progress':    j['progress'],
        'message':     j['message'],
        'steps':       j['steps'],
        'output_file': j['output_file'],
        'settings':    {k: v for k, v in (j.get('settings') or {}).items()
                        if k != 'subtitle_lines'},
    })


# ── GET /preview/<job_id> ─────────────────────────────────────
@app.route('/preview/<job_id>')
def preview(job_id):
    if job_id not in jobs:
        return jsonify({'error': 'Unknown job_id'}), 404
    j = jobs[job_id]
    if j['status'] != 'done' or not j['output_file']:
        return jsonify({'error': 'Not ready yet'}), 425
    return send_from_directory(str(OUTPUT_DIR), j['output_file'],
                               as_attachment=False, mimetype='video/mp4')


# ── GET /download/<job_id> ────────────────────────────────────
@app.route('/download/<job_id>')
def download(job_id):
    if job_id not in jobs:
        return jsonify({'error': 'Unknown job_id'}), 404
    j = jobs[job_id]
    if j['status'] != 'done' or not j['output_file']:
        return jsonify({'error': 'Not ready yet'}), 425
    return send_from_directory(str(OUTPUT_DIR), j['output_file'],
                               as_attachment=True,
                               download_name='reelforge_output.mp4')


# ── POST /parse_preview ───────────────────────────────────────
@app.route('/parse_preview', methods=['POST'])
def parse_preview():
    data     = request.get_json(force=True)
    tutorial = data.get('tutorial', '')
    settings = parse_tutorial(tutorial) if tutorial else get_default_settings()
    return jsonify({k: v for k, v in settings.items() if k != 'subtitle_lines'})


# ── POST /hook_suggest ────────────────────────────────────────
@app.route('/hook_suggest', methods=['POST'])
def hook_suggest():
    data  = request.get_json(force=True)
    topic = (data.get('topic') or '').strip()
    if not topic:
        # Return generic hooks when no topic given
        hooks = [
            "Wait till the ending…",
            "Nobody notices this…",
            "Watch carefully…",
            "They don't want you to see this",
            "This will change how you see everything",
            "Stop scrolling — watch this",
        ]
        return jsonify({'hooks': hooks, 'topic': ''})

    hooks = generate_hook_suggestions(topic, count=6)
    return jsonify({'hooks': hooks, 'topic': topic})


# ── POST /remove_video ────────────────────────────────────────
@app.route('/remove_video', methods=['POST'])
def remove_video():
    data   = request.get_json(force=True)
    job_id = data.get('job_id')
    if not job_id or job_id not in jobs:
        return jsonify({'ok': True})

    j = jobs[job_id]

    # Delete uploaded video
    vp = j.get('video_path')
    if vp and os.path.exists(vp):
        try:
            os.remove(vp)
        except OSError:
            pass

    # Delete all output files for this job
    for f in OUTPUT_DIR.glob(f'output_{job_id}*.mp4'):
        try:
            f.unlink()
        except OSError:
            pass
    for f in OUTPUT_DIR.glob(f'output_{job_id}*_settings.txt'):
        try:
            f.unlink()
        except OSError:
            pass

    del jobs[job_id]
    return jsonify({'ok': True, 'job_id': job_id})


# ════════════════════════════════════════════════════════════════
if __name__ == '__main__':
    print("""
╔══════════════════════════════════════════════════════════════╗
║          ReelForge Web App v2.0                             ║
║          Open: http://localhost:5000                        ║
╚══════════════════════════════════════════════════════════════╝
""")
    app.run(debug=True, port=5000, threaded=True)
