"""Styles, markup and script of the lyrics that lie over the cover art in the player page.

Plain strings, not f-strings: the braces are literal. The script uses the player's own globals
(``audio``, ``seekOffset``, ``currentIndex``, ``setTrack``) and is only added when lyrics are on.
"""

from __future__ import annotations

LYRICS_CSS = (
    # The lyrics reach beyond the cover, which therefore cannot clip its content any more.
    ".cover-container{position:relative;overflow:visible;}"
    ".cover-img{border-radius:inherit;display:block;}"
    ".lyrics[hidden],.btn-ctrl[hidden]{display:none;}"
    ".lyrics{position:absolute;z-index:1;inset:-52px auto;left:50%;transform:translateX(-50%);width:min(720px,94vw);animation:lyrics-in 0.35s ease;}"
    ".main-content:not(.single-item) .lyrics{width:min(600px,46vw);}"
    # Room for the part of the lyrics that hangs below the cover.
    ".main-content.lyrics-open .cover-container{margin-bottom:60px;}"
    "@keyframes lyrics-in{from{opacity:0;}}"
    ".lyrics-scroll{position:absolute;inset:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:none;padding:0 28px;text-align:center;-webkit-mask-image:linear-gradient(transparent,#000 16%,#000 84%,transparent);mask-image:linear-gradient(transparent,#000 16%,#000 84%,transparent);}"
    ".lyrics-scroll::-webkit-scrollbar{display:none;}"
    ".lyrics-scroll:focus-visible{outline:none;box-shadow:inset 0 0 0 2px var(--accent);}"
    # The spacers let the first and the last line reach the middle.
    ".lyrics-synced::before,.lyrics-synced::after{content:'';display:block;height:46%;}"
    # Lines must not form stacking contexts (no opacity or transform): only then do all the shadows,
    # which have a negative z-index, stay below the text of the neighbouring lines.
    ".lyric-line{position:relative;display:block;width:fit-content;max-width:100%;margin:0 auto 24px;padding:4px 6px;background:none;border:none;color:rgba(255,255,255,0.74);font-size:1.35rem;font-weight:700;line-height:1.3;text-align:center;cursor:pointer;transition:color 0.25s ease;overflow-wrap:anywhere;text-shadow:0 1px 4px rgba(0,0,0,0.8);}"
    ".lyric-line::before,.lyrics-plain::before{content:'';position:absolute;z-index:-1;inset:-1px -12px;border-radius:16px;background:rgba(8,7,6,0.7);filter:blur(7px);transition:background 0.25s ease;pointer-events:none;}"
    ".lyric-line:hover,.lyric-line.active{color:#fff;}"
    ".lyric-line.active::before{background:rgba(8,7,6,0.9);}"
    ".lyrics-plain::before{background:rgba(8,7,6,0.58);}"
    ".lyric-line:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:10px;}"
    ".lyric-pause{letter-spacing:6px;}"
    ".lyric-pause.active{animation:lyric-pulse 1.6s ease-in-out infinite;}"
    "@keyframes lyric-pulse{50%{color:rgba(255,255,255,0.45);}}"
    ".lyrics-plain{position:relative;width:fit-content;max-width:100%;margin:72px auto;padding:10px;white-space:pre-line;font-size:1.05rem;font-weight:500;line-height:1.55;color:#fff;overflow-wrap:anywhere;}"
    ".lyrics-note{display:block;margin-bottom:12px;font-size:0.8rem;color:#d6d3d1;}"
    ".btn-ctrl[aria-pressed='true']{color:var(--accent);}"
    "@media(max-width:900px){.main-content.lyrics-open{overflow-x:hidden;padding-top:52px;}.main-content .lyrics,.main-content:not(.single-item) .lyrics{width:96vw;}.lyrics-scroll{padding:0 20px;}.lyric-line{font-size:1.2rem;}.main-content.single-item .cover-container{width:min(74vw,40vh);}}"
    "@media(prefers-reduced-motion:reduce){.lyrics,.lyric-line,.lyric-line::before,.lyric-pause.active{animation:none;transition:none;}}"
)

LYRICS_PANEL = (
    '<div class="lyrics" id="lyrics" role="region" aria-label="Lyrics" hidden>'
    '<div class="lyrics-scroll" id="lyricsScroll" tabindex="0"></div></div>'
)

LYRICS_BUTTON = (
    '<button class="btn-ctrl" id="lyricsBtn" title="Lyrics" aria-label="Lyrics" aria-controls="lyrics" '
    'aria-pressed="false" hidden><i class="fa-solid fa-microphone-lines"></i></button>'
)

LYRICS_JS = """
const lyricsView=(()=>{
const PREF_KEY='guest_player_lyrics',FETCH_DELAY_MS=300,MANUAL_SCROLL_PAUSE_MS=4000,MAX_CACHED=100;
const panel=document.getElementById('lyrics'),scroller=document.getElementById('lyricsScroll'),btn=document.getElementById('lyricsBtn');
const reducedMotion=window.matchMedia('(prefers-reduced-motion: reduce)'),cache=new Map();
let key='',times=[],lines=[],active=-1,open=false,frame=0,timer=0,request=null,followAgainAt=0;
function readPref(){try{return localStorage.getItem(PREF_KEY);}catch{return null;}}
function savePref(value){try{localStorage.setItem(PREF_KEY,value);}catch{/* The choice then lasts for this page only. */}}
function position(){return seekOffset+(isFinite(audio.currentTime)?audio.currentTime:0);}
function lineAt(seconds){let low=0,high=times.length;while(low<high){const middle=(low+high)>>1;if(times[middle]<=seconds)low=middle+1;else high=middle;}return low-1;}
function centre(instant){
    const line=lines[active];
    if(!line||performance.now()<followAgainAt)return;
    // Scroll the panel itself: scrollIntoView would move the whole page on phones.
    scroller.scrollTo({top:line.offsetTop-(scroller.clientHeight-line.offsetHeight)/2,behavior:instant||reducedMotion.matches?'auto':'smooth'});
}
function update(instant=false){
    const next=lineAt(position());
    if(next===active&&!instant)return;
    if(lines[active]){lines[active].classList.remove('active');lines[active].removeAttribute('aria-current');lines[active].tabIndex=-1;}
    active=next;
    if(lines[active]){lines[active].classList.add('active');lines[active].setAttribute('aria-current','true');lines[active].tabIndex=0;centre(instant);}
    else if(performance.now()>=followAgainAt)scroller.scrollTo({top:0});
}
function run(){cancelAnimationFrame(frame);if(!open||!times.length||audio.paused)return;update();frame=requestAnimationFrame(run);}
function setOpen(value){
    open=value;panel.hidden=!value;btn.setAttribute('aria-pressed',String(value));mainContentEl.classList.toggle('lyrics-open',value);
    if(value){followAgainAt=0;update(true);run();}
}
function clear(){clearTimeout(timer);if(request)request.abort();request=null;times=[];lines=[];active=-1;btn.hidden=true;setOpen(false);scroller.replaceChildren();scroller.scrollTop=0;}
function showSynced(synced){
    scroller.className='lyrics-scroll lyrics-synced';
    times=synced.map(([seconds])=>seconds);
    lines=synced.map(([seconds,text])=>{
        const line=document.createElement('button');
        line.type='button';line.tabIndex=-1;line.dir='auto';
        line.className=text?'lyric-line':'lyric-line lyric-pause';
        line.textContent=text||'\\u2022\\u2022\\u2022';
        if(!text)line.setAttribute('aria-label','Instrumental');
        line.onclick=()=>{followAgainAt=0;setTrack(currentIndex,true,seconds);};
        return line;
    });
    scroller.replaceChildren(...lines);
}
function showPlain(text){
    scroller.className='lyrics-scroll';
    const block=document.createElement('div'),note=document.createElement('span');
    block.className='lyrics-plain';block.dir='auto';note.className='lyrics-note';note.textContent='These lyrics are not synced to the music.';
    block.append(note,text);scroller.replaceChildren(block);
}
function show(data){
    if(!data||(!data.synced&&!data.plain))return;
    btn.hidden=false;
    if(data.synced)showSynced(data.synced);else showPlain(data.plain);
    // Plain lyrics cannot follow the music, so they never cover the art by themselves.
    if(data.synced&&readPref()!=='0')setOpen(true);
}
async function fetchLyrics(track,trackKey){
    const controller=new AbortController();request=controller;
    try{
        const res=await fetch(`/api_guest/lyrics?${new URLSearchParams({provider:track.provider,id:track.id})}`,{signal:controller.signal});
        if(!res.ok)return;
        const data=await res.json();
        if(cache.size>=MAX_CACHED)cache.delete(cache.keys().next().value);
        cache.set(trackKey,data);
        if(trackKey===key)show(data);
    }catch(error){if(error.name!=='AbortError')console.warn('Could not load the lyrics',error);}
}
function load(track){
    const nextKey=track.provider&&track.id&&track.media_type!=='radio'?`${track.provider}\\n${track.id}`:'';
    // Seeking and looping restart the same track.
    if(nextKey&&nextKey===key){followAgainAt=0;if(open)update(true);return;}
    clear();key=nextKey;
    if(!key)return;
    if(cache.has(key))show(cache.get(key));
    else timer=setTimeout(()=>fetchLyrics(track,nextKey),FETCH_DELAY_MS);
}
function pauseFollowing(){followAgainAt=performance.now()+MANUAL_SCROLL_PAUSE_MS;}
for(const type of ['wheel','touchmove'])scroller.addEventListener(type,pauseFollowing,{passive:true});
scroller.addEventListener('keydown',(event)=>{if(['ArrowUp','ArrowDown','PageUp','PageDown','Home','End'].includes(event.key))pauseFollowing();});
btn.onclick=()=>{setOpen(!open);if(times.length)savePref(open?'1':'0');};
audio.addEventListener('play',run);
audio.addEventListener('seeked',run);
window.addEventListener('resize',()=>{if(open)update(true);});
return{load};
})();
"""
