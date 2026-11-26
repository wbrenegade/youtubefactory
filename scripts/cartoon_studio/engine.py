"""Cartoon Studio: local and deterministic 2D scene renderer."""
import array
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from PIL import Image, ImageDraw
from . import cartoon as legacy
from . import music, render2d, visemes, voices
FPS=12
RATE=22050
W,H=960,540

def find_tts():
    return shutil.which('espeak-ng') or shutil.which('espeak')

def synthesize(text, config, dst):
    voice=config.get('voice','en-us')
    if voice.startswith('kokoro:'):
        # FaceFree build: Kokoro is the only neural voice. A failure is an error, never a silent episode.
        return voices.synthesize(text,voice,config.get('speed',160),dst)
    tts=find_tts()
    if not tts: return False
    # eSpeak voices are restricted to known language/style strings.
    if not re.fullmatch(r'[A-Za-z0-9+_-]{1,32}',voice): voice='en-us'
    cmd=[tts,'-v',voice,'-s',str(config.get('speed',155)),'-w',str(dst),text]
    done=subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=45)
    return done.returncode==0 and dst.exists() and dst.stat().st_size>44

def silence(seconds):
    """Whole 16-bit samples of silence. An odd byte count would shift every later line by half a sample and turn it into static."""
    return b'\0\0'*max(0,int(round(seconds*RATE)))

def read_audio(src,dst):
    subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-i',str(src),'-ac','1','-ar',str(RATE),'-c:a','pcm_s16le',str(dst)],check=True,timeout=90)
    with wave.open(str(dst),'rb') as wf:return wf.readframes(wf.getnframes())

def duration_str(seconds):
    ms=int(round(seconds*1000));h,ms=divmod(ms,3600000);m,ms=divmod(ms,60000);s,ms=divmod(ms,1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'

def create_frame(project,line,index,t,duration,pcm,size=(W,H)):
    story=dict(project)
    story['setting']=line.get('setting') or project.get('setting','Garage')
    story['characters']=dict(list(project['characters'].items())[:4])
    return render2d.frame(story,line,index,t,duration,pcm,size)
def still(project,idx=0):
    line=project['lines'][min(max(0,idx),len(project['lines'])-1)]
    return create_frame(project,line,idx,0.4,2.5,b'')

def render(project,destination,progress=None,stop=None):
    if not shutil.which('ffmpeg'): raise RuntimeError('FFmpeg is not installed or unavailable on PATH')
    destination=Path(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    subtitles=[]
    with tempfile.TemporaryDirectory(prefix='cartoon_studio_') as td:
        work=Path(td)
        parts=[];elapsed=0.0
        for i,line in enumerate(project['lines']):
            if stop and stop.is_set():raise RuntimeError('Render cancelled')
            src=work/f'voice_{i}.wav'
            config=project['characters'][line['speaker']]
            has_voice=synthesize(line['text'],config,src)
            pcm=read_audio(src,work/f'clean_{i}.wav') if has_voice else b''
            cues=visemes.rhubarb_cues(work/f'clean_{i}.wav') if pcm else None
            voice_secs=len(pcm)/(2*RATE) if pcm else max(1.4,len(line['text'])/15)
            pause=float(line.get('pause',0.35))
            fr_=int(project.get('fps',12))
            duration=math.ceil((voice_secs+pause)*fr_)/fr_
            pause=duration-voice_secs
            if not pcm:pcm=silence(voice_secs)
            pcm+=silence(pause)
            subtitles.append((elapsed,elapsed+voice_secs,line['speaker']+': '+line['text']))
            prev=project['lines'][i-1].get('setting') if i else None
            cur=line.get('setting') or project.get('setting','Garage')
            changed=i==0 or cur!=(prev or project.get('setting','Garage'))
            extra=dict(_cues=cues,_t0=elapsed,_voice=voice_secs)
            if changed:extra.update(_caption=cur,_fade_in=0.3)
            elapsed+=duration
            parts.append((dict(line,**extra),duration,pcm))
            if progress:progress(round((i+1)/max(1,len(project['lines']))*15),f'Preparing voice {i+1}/{len(project["lines"])}')
        audio_path=work/'dialogue.wav'
        with wave.open(str(audio_path),'wb') as wf:
            wf.setnchannels(1);wf.setsampwidth(2);wf.setframerate(RATE);wf.writeframes(b''.join(x[2] for x in parts))
        mood=project.get('music','none')
        track=music.track(mood) if mood in music.SPEC else None
        if track:
            mixed=work/'mixed.wav'
            fade=max(0.0,elapsed-1.2)
            fc=('[0:a]asplit=2[v][sc];[1:a]volume=0.4[m];[m][sc]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=500[duck];'
                f'[v][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.9,afade=t=out:st={fade:.2f}:d=1.2[a]')
            subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-i',str(audio_path),'-stream_loop','-1','-i',str(track),'-filter_complex',fc,'-map','[a]','-t',f'{elapsed:.2f}','-c:a','pcm_s16le',str(mixed)],check=True,timeout=180)
            audio_path=mixed
        res=project.get('resolution','720p')
        target=(1920,1080) if res=='1080p' else (1280,720) if res=='720p' else (960,540)
        fr=int(project.get('fps',12))
        video_args=['ffmpeg','-nostdin','-y','-hide_banner','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{target[0]}x{target[1]}','-r',str(fr),'-i','pipe:0','-i',str(audio_path),'-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-movflags','+faststart','-shortest',str(destination)]
        process=subprocess.Popen(video_args,stdin=subprocess.PIPE,stderr=subprocess.PIPE)
        total_frames=sum(math.ceil(x[1]*fr) for x in parts)
        completed=0
        try:
            for i,(line,seconds,pcm) in enumerate(parts):
                for n in range(math.ceil(seconds*fr)):
                    if stop and stop.is_set():raise RuntimeError('Render cancelled')
                    img=create_frame(project,line,i,n/fr,seconds,pcm,target)
                    try:process.stdin.write(img.tobytes())
                    except BrokenPipeError:raise RuntimeError('FFmpeg failed: '+process.stderr.read().decode(errors='replace')[-1000:])
                    completed+=1
                    if progress and completed%max(1,fr)==0:
                        progress(min(99,15+int(84*completed/total_frames)),f'Rendering scene {i+1}/{len(parts)}')
            process.stdin.close()
            error=process.stderr.read().decode(errors='replace')
            process.stderr.close()
            if process.wait()!=0:raise RuntimeError('FFmpeg failed: '+error[-1000:])
        except Exception:
            try: process.stdin.close()
            except Exception:pass
            process.kill();process.wait()
            destination.unlink(missing_ok=True)
            raise
    srt=destination.with_suffix('.srt')
    srt.write_text('\n\n'.join(f'{i}\n{duration_str(start)} --> {duration_str(end)}\n{text}' for i,(start,end,text) in enumerate(subtitles,1))+'\n',encoding='utf8')
    still(project).save(destination.with_suffix('.png'))
    if progress:progress(100,'Complete')
    return {'duration':round(elapsed,2),'size':destination.stat().st_size,'subtitles':srt.name}
