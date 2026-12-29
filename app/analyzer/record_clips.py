"""BETA: record real Quake Live gameplay MP4s of the flagged / evidence clips.

For each clip it launches Quake Live straight into the clip, screen-records it with ffmpeg, and saves an MP4 right
next to the clip in qla_reports\\clips (same name, .mp4). Quake Live is asked to quit when the clip ends, which is how
the recording knows when to stop. The MP4s play in any media player, on any PC, without Quake Live.

Before the first run:
  1. py -m pip install imageio-ffmpeg
  2. In Quake Live settings, set the display mode to Windowed or Borderless (not exclusive fullscreen), otherwise the
     recording may come out black.
  3. Close Quake Live.

Usage:
  py record_clips.py --test          record just one clip so you can check it
  py record_clips.py                 record every clip that doesn't have a gameplay video yet
  py record_clips.py NAME [NAME...]  record specific clips (file names in qla_reports\\clips, with or without .dm_91)
Do not use the mouse or keyboard while it records.
"""
import os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_analyzer import desktop  # noqa: E402

PROC = 'quakelive_steam.exe'
LOAD_TIMEOUT = 60
MAX_SECONDS = 75


def ql_running():
    out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq %s' % PROC], capture_output=True, text=True).stdout
    return PROC.lower() in out.lower()


def kill_ql():
    subprocess.run(['taskkill', '/IM', PROC, '/F'], capture_output=True)


def clip_seconds(path):
    """Length of a demo clip, measured with the analyzer's extractor (falls back to 9 s)."""
    import tempfile, shutil, csv
    exe = os.path.join(HERE, 'qla_extract.exe')
    tmp = tempfile.mkdtemp(prefix='qla_len_')
    try:
        subprocess.run([exe, path, tmp], capture_output=True, timeout=120, creationflags=0x08000000)
        with open(os.path.join(tmp, 'pov.csv'), newline='') as f:
            r = csv.reader(f)
            i = next(r).index('t')
            ts = [int(row[i]) for row in r if len(row) > i]
        return max(1.0, (max(ts) - min(ts)) / 1000.0)
    except Exception:
        return 9.0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def record(name, out_mp4, ffmpeg, seconds):
    raw = out_mp4[:-4] + '.raw.mkv'
    os.startfile('steam://run/282440//+set nextdemo quit +demo %s' % name)
    t0 = time.time()
    while not ql_running():
        if time.time() - t0 > LOAD_TIMEOUT:
            return 'Quake Live did not start'
        time.sleep(0.5)
    rec = subprocess.Popen([ffmpeg, '-y', '-loglevel', 'error', '-f', 'gdigrab', '-framerate', '30', '-draw_mouse', '0',
                            '-i', 'desktop', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p',
                            raw], stdin=subprocess.PIPE, creationflags=0x08000000)
    started = time.time()
    quit_by_itself = False
    while time.time() - started < MAX_SECONDS:
        if not ql_running():
            quit_by_itself = True
            break
        time.sleep(0.25)
    try:
        rec.stdin.write(b'q')
        rec.stdin.flush()
    except OSError:
        pass
    try:
        rec.wait(timeout=20)
    except subprocess.TimeoutExpired:
        rec.kill()
    if not quit_by_itself:
        kill_ql()
        time.sleep(2)
    if not os.path.exists(raw):
        return 'recording failed (no output from ffmpeg)'
    if quit_by_itself:
        # the clip is the last ~9 seconds before Quake Live closed
        cmd = [ffmpeg, '-y', '-loglevel', 'error', '-sseof', '-%.1f' % (seconds + 1.0), '-i', raw,
               '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
               out_mp4]
        note = 'ok'
    else:
        cmd = [ffmpeg, '-y', '-loglevel', 'error', '-i', raw, '-c', 'copy', '-movflags', '+faststart', out_mp4]
        note = ('Quake Live did not close by itself when the clip ended, so the full recording was kept '
                '(including loading). Trim it manually.')
    subprocess.run(cmd, capture_output=True)
    try:
        os.remove(raw)
    except OSError:
        pass
    return note if os.path.exists(out_mp4) else 'could not write the MP4'


def main():
    if os.name != 'nt':
        sys.exit('This recorder only runs on Windows.')
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit('Run this first:  py -m pip install imageio-ffmpeg')
    reports = os.path.join(desktop(), 'qla_reports')
    clip_dir = os.path.join(reports, 'clips')
    out_dir = clip_dir
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    names = [os.path.splitext(a)[0] for a in args] or sorted(
        os.path.splitext(f)[0] for f in os.listdir(clip_dir) if f.lower().endswith('.dm_91'))
    names = [n for n in names if not os.path.exists(os.path.join(out_dir, n + '.mp4'))]
    if '--test' in sys.argv:
        names = names[:1]
    if not names:
        print('Nothing to record: every clip in', clip_dir, 'already has a gameplay MP4 next to it.')
        return
    if ql_running():
        sys.exit('Please close Quake Live first, then run this again.')
    print('Recording %d clip(s). Do not touch the mouse or keyboard until it finishes.' % len(names))
    for i, n in enumerate(names, 1):
        print('  [%d/%d] %s ...' % (i, len(names), n), end=' ', flush=True)
        res = record(n, os.path.join(out_dir, n + '.mp4'), ffmpeg, clip_seconds(os.path.join(clip_dir, n + '.dm_91')))
        print(res)
        time.sleep(3)
    print('Done. Each gameplay MP4 is next to its clip in', out_dir)


if __name__ == '__main__':
    main()
