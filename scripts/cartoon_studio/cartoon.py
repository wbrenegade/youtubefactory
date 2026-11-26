"""Small zero-GPU 2D cartoon generator. Requires Pillow + FFmpeg; eSpeak optional."""
import argparse
import functools
import io
import json
import math
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, RATE = 960, 540, 12, 22050
PAUSE_SEC = 0.28


@functools.lru_cache(maxsize=None)
def font(size, bold=False):
    names = (["DejaVuSans-Bold.ttf", "arialbd.ttf"] if bold else ["DejaVuSans.ttf", "arial.ttf"])
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def cmd(args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def make_voice(text, voice, destination):
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        return False
    try:
        cmd([exe, "-v", voice, "-s", "155", "-w", str(destination), text])
        return True
    except subprocess.CalledProcessError:
        return False


def audio_pcm(source, destination):
    cmd(["ffmpeg", "-loglevel", "error", "-y", "-i", str(source), "-ac", "1", "-ar", str(RATE), "-acodec", "pcm_s16le", str(destination)])
    with wave.open(str(destination), "rb") as f:
        return f.readframes(f.getnframes())


def amp_at(audio, sec):
    """Audio-driven mouth motion from mean absolute signal magnitude."""
    import array
    lo = int(max(0, sec - 0.035) * RATE) * 2
    hi = int((sec + 0.035) * RATE) * 2
    clip = audio[lo:min(len(audio), hi)]
    if len(clip) < 10:
        return 0
    samples = array.array('h')
    samples.frombytes(clip[:len(clip) - len(clip) % 2])
    return sum(abs(s) for s in samples[::3]) / max(1, len(samples[::3])) / 32768


def background(d, setting):
    d.rectangle((0, 0, W, H), fill="#b8cad7")
    d.rectangle((0, 0, W, 96), fill="#97b0c0")
    d.rectangle((0, 365, W, H), fill="#626e73")
    d.rectangle((0, 350, W, 367), fill="#43515a")
    d.rectangle((90, 120, 350, 347), fill="#637783", outline="#263b4b", width=6)
    for x in range(110, 340, 56):
        d.line((x, 123, x, 340), fill="#324e60", width=3)
    d.rectangle((655, 105, 880, 330), fill="#c1d3df", outline="#43586b", width=7)
    d.rectangle((685, 135, 850, 290), fill="#78909c")
    d.ellipse((735, 180, 812, 257), fill="#efbd58", outline="#34414e", width=5)
    d.text((W//2, 38), setting.upper(), font=font(29, True), fill="#243441", anchor="mm")


def character(d, x, y, name, config, mouth, blink=False, active=False):
    skin = config.get("skin", "#cf946c")
    shirt = config.get("shirt", "#225ea8")
    # Torso + shoulders
    d.rounded_rectangle((x-105, y+54, x+105, y+280), radius=45, fill=shirt, outline="#26323f", width=7)
    d.rectangle((x-18, y+37, x+18, y+85), fill=skin)
    d.ellipse((x-83, y-104, x+83, y+80), fill=skin, outline="#26323f", width=7)
    # Hairline + ears
    d.pieslice((x-86, y-112, x+86, y+20), 180, 355, fill="#303036")
    d.ellipse((x-94, y-5, x-72, y+27), fill=skin, outline="#26323f", width=3)
    d.ellipse((x+72, y-5, x+94, y+27), fill=skin, outline="#26323f", width=3)
    for eye in (x-35, x+35):
        if blink:
            d.line((eye-14, y-11, eye+14, y-11), fill="#20252b", width=5)
        else:
            d.ellipse((eye-13, y-23, eye+13, y+3), fill="white", outline="#26323f", width=3)
            d.ellipse((eye-5, y-15, eye+5, y-3), fill="#20252b")
    d.line((x-10, y+21, x+8, y+26), fill="#9a613e", width=3)
    opening = max(2, int(min(24, mouth*220))) if active else 3
    d.ellipse((x-29, y+43-opening//2, x+29, y+43+opening//2), fill="#48232d", outline="#20252b", width=3)
    d.text((x, y+144), name.upper(), anchor="mm", fill="white", font=font(25, True), stroke_width=2, stroke_fill="#283747")


def wrap_text(d, text, max_px, face):
    words, rows, line = text.split(), [], ""
    for word in words:
        test = f"{line} {word}".strip()
        if d.textbbox((0, 0), test, font=face)[2] <= max_px:
            line = test
        else:
            if line: rows.append(line)
            line = word
    if line: rows.append(line)
    return rows


def frame(story, line, index, t, duration, pcm):
    im = Image.new("RGB", (W, H), "#b8cad7")
    d = ImageDraw.Draw(im)
    background(d, story.get("setting", "Cartoon Studio"))
    names = list(story["characters"])
    active = line["speaker"]
    # Slight camera movement and speaker-centered focus via scale-free shot layout.
    focus = -16 if active == names[0] else 16
    for i, name in enumerate(names[:2]):
        x = (280 if i == 0 else 680) + focus
        mouth = amp_at(pcm, t) if name == active else 0
        if not pcm and name == active:
            mouth = 0.08 if int(t*7)%3 else 0
        blink = (int((t + i*1.23) * FPS) % 49) in (0, 1)
        character(d, x, 245 + int(2*math.sin(t*3+i)), name, story["characters"][name], mouth, blink, name == active)
    d.rounded_rectangle((62, 404, 898, 516), radius=18, fill="#152333", outline="#e6e6e6", width=3)
    d.text((88, 419), active + ":", font=font(23, True), fill="#ffd671")
    lines = wrap_text(d, line["text"], 775, font(25, True))
    for i, txt in enumerate(lines[:2]):
        d.text((88, 450+i*30), txt, font=font(25, True), fill="white")
    d.rectangle((62, 527, int(62+836*min(1,t/duration)), 532), fill="#f7c552")
    return im


def render(story, output, base_dir=None, allow_audio_paths=True):
    if not shutil.which('ffmpeg'):
        raise RuntimeError('FFmpeg must be installed and available on PATH')
    names = list(story.get('characters', {}))
    if len(names) != 2:
        raise ValueError('MVP currently requires exactly two characters')
    lines = story.get('lines', [])
    if not 1 <= len(lines) <= 40:
        raise ValueError('Provide between 1 and 40 dialogue lines')
    if any(line.get('speaker') not in names or not isinstance(line.get('text'), str) or len(line['text'])>220 for line in lines):
        raise ValueError('Each line requires a valid speaker and text of <=220 characters')
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        items, audio_chunks = [], []
        for i, line in enumerate(lines):
            src = None
            if line.get('audio'):
                if not allow_audio_paths:
                    raise ValueError('Audio paths are disabled in HTTP API')
                src = (Path(base_dir or '.') / line['audio']).resolve()
                if not src.is_file():
                    raise FileNotFoundError(src)
            else:
                src = work / f'speech_{i}.wav'
                if not make_voice(line['text'], story['characters'][line['speaker']].get('voice','en-us'), src):
                    src = None
            pcm = b''
            if src:
                pcm = audio_pcm(src, work/f'pcm_{i}.wav')
            sec = len(pcm)/(RATE*2) if pcm else max(1.6, len(line['text'])/15)
            duration = sec + PAUSE_SEC
            if not pcm:
                pcm = b'\0\0' * int(sec*RATE)
            pcm += b'\0' * (int(PAUSE_SEC*RATE)*2)
            items.append((line, duration, pcm))
            audio_chunks.append(pcm)
        audio_file = work / 'voice.wav'
        with wave.open(str(audio_file), 'wb') as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(RATE)
            wf.writeframes(b''.join(audio_chunks))
        args = ['ffmpeg','-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}','-r',str(FPS),'-i','pipe:0','-i',str(audio_file),'-c:v','libx264','-preset','veryfast','-crf','23','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-shortest',str(output)]
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for i, (line, duration, pcm) in enumerate(items):
                for n in range(math.ceil(duration*FPS)):
                    img = frame(story,line,i,n/FPS,duration,pcm)
                    proc.stdin.write(img.tobytes())
            proc.stdin.close()
            err = proc.stderr.read().decode('utf-8', errors='replace')
            if proc.wait() != 0:
                raise RuntimeError('FFmpeg render failed: '+err[-1000:])
        except Exception:
            proc.kill(); proc.wait()
            raise
    return output


def main():
    parser = argparse.ArgumentParser(description='Generate a 2D cartoon video from a JSON script')
    parser.add_argument('story', type=Path)
    parser.add_argument('--out', type=Path, default=Path('output/cartoon.mp4'))
    args = parser.parse_args()
    data = json.loads(args.story.read_text(encoding='utf-8'))
    print('Created:', render(data, args.out, args.story.parent))


if __name__ == '__main__':
    main()
