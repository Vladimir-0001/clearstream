'use strict';
// Real openPlayer handlers, through Options (not direct activation of hidden advanced buttons).
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {player, text} = require('./player_harness.js');
const cls = (t,c) => t.elements.find(n=>String(n.attrs.class||'').split(' ').includes(c));
const menu = (t,name) => t.elements.find(n=>n.attrs.role==='menu' && n.attrs['aria-label']===name);
const button = (t,name) => t.elements.find(n=>n.tag==='button' && (n.attrs['aria-label']===name || text(n)===name));
const click = (b,detail=0) => { b.emit('click',{detail}); if(typeof b.onclick==='function')b.onclick(); };
const escape = t => t.$('#player-dialog').emit('keydown',{key:'Escape',target:t.ctx.document.activeElement});
const contains = n => { n.contains=x=>n===x||n.children.some(c=>c===x||c.contains?.(x));n.children.forEach(contains); };
async function setup(optional=true,storeApp=false) {
 const t=player({mediaEvents:true,info:{audio:optional?[{codec:'aac',channels:2},{codec:'aac',channels:2,language:'fr'}]:[{codec:'aac',channels:2}]}});
 let pip=0,airplay=0;
 if(optional){
  t.ctx.document.pictureInPictureEnabled=true;
  t.Element.prototype.requestPictureInPicture=function(){pip++;t.ctx.document.pictureInPictureElement=this;this.emit('enterpictureinpicture');return Promise.resolve();};
  t.Element.prototype.webkitShowPlaybackTargetPicker=function(){airplay++;};
 }
 if(storeApp)t.ctx.state.playerOnly=true;
 await t.open();await t.answer();
 for(const n of t.elements.filter(n=>n.attrs.role==='menu'))contains(n);
 if(optional)t.video().emit('webkitplaybacktargetavailabilitychanged',{availability:'available'});
 return {t,pip:()=>pip,airplay:()=>airplay};
}
test('Options routes Speed/Quality/Audio through choice menus, Back/Escape and selection return valid focus',async()=>{
 const {t}=await setup();const options=button(t,'Options'),root=menu(t,'Options');
 assert.ok(root.hidden);assert.ok(!cls(t,'player-options').children.includes(button(t,'Playback speed 1x')));
 for(const [name,sub] of [['Playback speed 1x','Playback speed'],['Quality: Auto','Quality'],['Audio track: Track 1 · Stereo','Audio track']]){
  click(options);assert.equal(root.hidden,false);const advanced=button(t,name);assert.ok(root.children.includes(advanced));
  click(advanced);const child=menu(t,sub);assert.equal(root.hidden,true);assert.equal(child.hidden,false);
  assert.ok(child.children.includes(t.ctx.document.activeElement));
  escape(t);assert.equal(child.hidden,true);assert.equal(root.hidden,false);assert.equal(t.ctx.document.activeElement,advanced);
  click(advanced);click(child.children[0]);assert.equal(root.hidden,false);assert.equal(t.ctx.document.activeElement,advanced);
  escape(t);assert.equal(root.hidden,true);assert.equal(t.ctx.document.activeElement,options);
 }
 click(options);click(button(t,'Playback speed 1x'));const speed=menu(t,'Playback speed');
 click(speed.children.find(n=>n._value===1.5));t.video().emit('ratechange');
 assert.equal(speed.hidden,true);assert.equal(t.ctx.document.activeElement,options);
 click(options);assert.ok(root.children.some(n=>text(n)==='Speed 1.5x'));
 escape(t);assert.equal(t.ctx.document.activeElement,options);
});
test('the store app offers no AirPlay, also with a receiver nearby; its Mini player stays',async()=>{
 const x=await setup(true,true),{t}=x;
 click(button(t,'Options'));
 assert.equal(button(t,'AirPlay').hidden,true);assert.equal(button(t,'Mini player').hidden,false);
});
test('Options keeps genuine PiP/AirPlay callbacks and capability visibility; direct common controls remain',async()=>{
 const x=await setup(),{t}=x,options=button(t,'Options'),root=menu(t,'Options');
 const pip=button(t,'Mini player'),airplay=button(t,'AirPlay');
 assert.equal(pip.hidden,false);assert.equal(airplay.hidden,false);
 // Day 29 (owner P0; tests/d29_pip.cjs): PiP is one tap on the bar, never inside Options' scroll box.
 assert.ok(cls(t,'player-options').children.includes(pip));assert.ok(!root.children.includes(pip));
 click(pip);await t.flush();assert.equal(x.pip(),1);assert.equal(root.hidden,true);
 click(options);click(airplay);assert.equal(x.airplay(),1);assert.equal(root.hidden,true);
 t.video().webkitCurrentPlaybackTargetIsWireless=true;t.video().emit('webkitcurrentplaybacktargetiswirelesschanged');
 assert.equal(airplay.attrs['aria-label'],'AirPlay: Connected');
 assert.ok(cls(t,'player-options').children.includes(cls(t,'player-sound')));
 assert.ok(cls(t,'player-options').children.includes(button(t,'Subtitles: Off')));
 const plain=await setup(false);click(button(plain.t,'Options'));
 assert.equal(button(plain.t,'Mini player').hidden,true);assert.equal(button(plain.t,'AirPlay').hidden,true);
 // Calm player (docs/CALM.md): Playback stats is Options' one more item, where a wait's facts live.
 const shown=menu(plain.t,'Options').children.filter(n=>n.tag==='button'&&!n.hidden);
 assert.equal(shown.length,3,'only Speed, Quality and Playback stats, no invented Audio or casting');
 assert.equal(text(shown[2]),'Playback stats');
});
