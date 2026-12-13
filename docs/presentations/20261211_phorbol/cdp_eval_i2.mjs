// Evaluate an arbitrary JS expression in the rendered deck (headless Chrome via CDP).
// Usage: node cdp_eval.mjs "<expression>"
import {spawn} from 'node:child_process';
import {mkdtempSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const chrome='C:/Program Files/Google/Chrome/Application/chrome.exe';
const url='file:///E:/Calculations/AI4S_ML_Studys/Phobol/presentations/phorbol-mechanism-ml/index2.html#/3';
const port=9379;
const expr=process.argv[2]||'document.title';
const profile=mkdtempSync(join(tmpdir(),'phorbol-cdp-'));
const proc=spawn(chrome,['--headless=new','--disable-gpu',`--remote-debugging-port=${port}`,`--user-data-dir=${profile}`,'--allow-file-access-from-files','--window-size=1920,1080',url],{stdio:'ignore'});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
let ws;
try{
  let wsUrl;
  for(let i=0;i<60;i++){try{const tabs=await(await fetch(`http://127.0.0.1:${port}/json/list`)).json();wsUrl=tabs.find(t=>t.type==='page')?.webSocketDebuggerUrl;if(wsUrl)break;}catch{}await sleep(400);}
  if(!wsUrl)throw new Error('Cannot attach to Chrome');
  ws=new WebSocket(wsUrl);await new Promise((res,rej)=>{ws.onopen=res;ws.onerror=rej;});
  await sleep(2500);
  const send=(id,method,params)=>new Promise((res,rej)=>{const h=e=>{const m=JSON.parse(e.data);if(m.id===id){ws.removeEventListener('message',h);m.error?rej(new Error(JSON.stringify(m.error))):res(m);}};ws.addEventListener('message',h);ws.send(JSON.stringify({id,method,params}));});
  const r=await send(1,'Runtime.evaluate',{expression:expr,returnByValue:true,awaitPromise:true});
  console.log(JSON.stringify(r.result.result.value,null,1));
} catch(e){console.error(String(e));process.exitCode=1;} finally{try{ws?.close();}catch{} proc.kill();}

