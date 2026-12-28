"""Render a minute of agent life in every live style and build a local player.

Reading, thinking, answering, coding, tools, a question to the user, the end.
Needs FFmpeg. Nothing is played until you press a button in build/player.html.
"""
from concurrent.futures import ThreadPoolExecutor
import html
import subprocess

from run import BUILD, HERE
from test_radio import LAB, NAMES

PAGE='''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Радио Zarya</title><style>
:root{color-scheme:dark}body{margin:0;background:#0d0f14;color:#e8e6df;font:16px/1.5 system-ui,sans-serif}
main{max-width:760px;margin:auto;padding:32px 20px 64px}h1{font-size:28px;margin:0 0 4px}p{color:#a5a29a;margin:0 0 24px}
#list{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}
button{font:inherit;color:inherit;background:#191c24;border:1px solid #2b303c;border-radius:8px;padding:12px 14px;text-align:left;cursor:pointer}
button:hover{border-color:#5d6679}button:focus-visible{outline:2px solid #f2b84b;outline-offset:2px}
button[aria-pressed=true]{background:#f2b84b;border-color:#f2b84b;color:#15120a;font-weight:600}
audio{width:100%;margin:0 0 20px}</style>
<main><h1>Радио Zarya</h1><p>Минута работы агента в каждом стиле: чтение, размышление, ответ, код, инструменты, вопрос, финал. Место в записи сохраняется при смене стиля.</p>
<audio id="a" controls preload="none"></audio><div id="list">@</div></main>
<script>const a=document.getElementById('a'),b=[...document.querySelectorAll('button')];a.volume=.5;
b.forEach(x=>x.onclick=()=>{const t=a.currentTime;b.forEach(y=>y.setAttribute('aria-pressed',y===x));a.src=x.dataset.src;
a.onloadedmetadata=()=>{a.currentTime=Math.min(t,a.duration-1)};a.play()})</script></html>'''


def make(i):
    out=BUILD/'demo'/f'{NAMES[i]}.mp3'
    wav=out.with_suffix('.wav')
    subprocess.run([LAB,'render',wav,str(i),'story','41'],check=True)
    subprocess.run(['ffmpeg','-v','error','-y','-i',wav,'-c:a','libmp3lame','-b:a','192k',out],check=True)
    wav.unlink()


if __name__=='__main__':
    if not LAB.is_file(): raise SystemExit('Run lab.cmd first')
    (BUILD/'demo').mkdir(parents=True,exist_ok=True)
    with ThreadPoolExecutor(8) as pool: list(pool.map(make,range(len(NAMES))))
    rows=''.join(f'<button aria-pressed="false" data-src="demo/{html.escape(n)}.mp3">{html.escape(n)}</button>' for n in NAMES)
    (BUILD/'player.html').write_text(PAGE.replace('@',rows),encoding='utf-8')
    print('Open',BUILD/'player.html')
