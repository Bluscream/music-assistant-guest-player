"""Styles, markup and script of the lyrics that lie over the cover art in the player page.

Plain strings, not f-strings: the braces are literal. The script uses the player's own globals
(``audio``, ``seekOffset``, ``currentIndex``, ``setTrack``) and is only added when lyrics are on.
"""

from __future__ import annotations

LYRICS_CSS = (
    ".cover-container{position:relative;}"
    ".lyrics[hidden],.btn-ctrl[hidden]{display:none;}"
    ".lyrics{position:absolute;inset:0;overflow:hidden;animation:lyrics-in 0.35s ease;}"
    "@keyframes lyrics-in{from{opacity:0;}}"
    ".lyrics-bg{position:absolute;inset:-12%;background-size:cover;background-position:center;filter:blur(22px) brightness(0.38) saturate(1.3);}"
    ".lyrics-scroll{position:absolute;inset:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:none;padding:0 22px;text-align:left;-webkit-mask-image:linear-gradient(transparent,#000 18%,#000 82%,transparent);mask-image:linear-gradient(transparent,#000 18%,#000 82%,transparent);}"
    ".lyrics-scroll::-webkit-scrollbar{display:none;}"
    ".lyrics-scroll:focus-visible{outline:none;box-shadow:inset 0 0 0 2px var(--accent);}"
    # The spacers let the first and the last line reach the middle.
    ".lyrics-synced::before,.lyrics-synced::after{content:'';display:block;height:45%;}"
    ".lyric-line{display:block;width:100%;padding:7px 0;background:none;border:none;color:#fff;font-size:1.3rem;font-weight:700;line-height:1.3;text-align:start;cursor:pointer;opacity:0.62;transform-origin:left center;transition:opacity 0.25s ease,transform 0.25s ease;overflow-wrap:anywhere;text-shadow:0 1px 6px rgba(0,0,0,0.5);}"
    ".lyric-line:hover{opacity:0.85;}"
    ".lyric-line:focus-visible{outline:2px solid var(--accent);outline-offset:-2px;border-radius:8px;}"
    ".lyric-line.active{opacity:1;transform:scale(1.04);}"
    ".lyric-pause{letter-spacing:6px;}"
    ".lyric-pause.active{animation:lyric-pulse 1.6s ease-in-out infinite;}"
    "@keyframes lyric-pulse{50%{opacity:0.45;}}"
    ".lyrics-plain{padding:48px 0;white-space:pre-line;font-size:1.05rem;font-weight:500;line-height:1.55;color:#fff;text-shadow:0 1px 6px rgba(0,0,0,0.5);overflow-wrap:anywhere;}"
    ".lyrics-note{display:block;margin-bottom:12px;font-size:0.8rem;color:#d6d3d1;}"
    ".btn-ctrl[aria-pressed='true']{color:var(--accent);}"
    "@media(max-width:900px){.main-content.lyrics-open .cover-container{width:min(92vw,50vh);flex-shrink:0;}.lyric-line{font-size:1.2rem;}}"
    "@media(prefers-reduced-motion:reduce){.lyrics,.lyric-line,.lyric-pause.active{animation:none;transition:none;}}"
)

LYRICS_PANEL = (
    '<div class="lyrics" id="lyrics" role="region" aria-label="Lyrics" hidden>'
    '<div class="lyrics-bg" id="lyricsBg"></div>'
    '<div class="lyrics-scroll" id="lyricsScroll" tabindex="0"></div></div>'
)

LYRICS_BUTTON = (
    '<button class="btn-ctrl" id="lyricsBtn" title="Lyrics" aria-label="Lyrics" aria-controls="lyrics" '
    'aria-pressed="false" hidden><i class="fa-solid fa-microphone-lines"></i></button>'
)

LYRICS_JS = """
const lyricsView=(()=>{
const PREF_KEY='guest_player_lyrics',FETCH_DELAY_MS=300,MANUAL_SCROLL_PAUSE_MS=4000,MAX_CACHED=100;
const panel=document.getElementById('lyrics'),scroller=document.getElementById('lyricsScroll'),bg=document.getElementById('lyricsBg'),btn=document.getElementById('lyricsBtn');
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
function load(track,image){
    bg.style.backgroundImage=`url(${JSON.stringify(image)})`;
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
