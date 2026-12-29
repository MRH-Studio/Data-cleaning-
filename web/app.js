"use strict";
const $ = id => document.getElementById(id);
let loaded = false, busy = false, currentFile = null, applied = {}, aiReady = false, aiPlan = null;
const fileInput = $("file"), columns = $("columns");
const multi = {normalize_text:"columns",trim_text:"trim",upper_text:"upper",numeric_columns:"numeric",date_columns:"dates",drop_columns:"drop",fill_columns:"fill"};
const bools = {remove_nulls:"nulls",drop_duplicates:"duplicates",remove_blank_rows:"blank",standardize_headers:"headers"};
function controls() {
  $("load").disabled = busy || !currentFile;
  $("clean").disabled = busy || !loaded;
  $("download").disabled = busy || !loaded;
  for (const id of Object.values(multi)) $(id).disabled = busy || !loaded;
  $("suggest").disabled = busy || !loaded || !aiReady || !$("consent").checked || !$("ai-code").value;
  $("use-plan").disabled = busy || !aiPlan;
  fileInput.disabled = busy;
}
function status(message, error=false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}
function draw(result) {
  const table = document.createElement("table"), head = table.createTHead().insertRow();
  result.columns.forEach(c => { const th = document.createElement("th"); th.textContent = c; head.append(th); });
  const body = table.createTBody();
  result.preview.forEach(row => {
    const tr = body.insertRow();
    row.forEach(value => { const cell = tr.insertCell(); cell.textContent = value === null ? "" : String(value); });
  });
  $("table-box").replaceChildren(table);
  $("rows").textContent = result.rows;
  $("count").textContent = result.columns.length;
  $("missing").textContent = result.missing;
  $("dups").textContent = result.duplicates;
  $("file-name").textContent = currentFile.name;
  const quality=document.createElement("table"), qh=quality.createTHead().insertRow();
  for(const title of ["Column","Missing","Unique","Numeric-like","Whitespace"]){const th=document.createElement("th");th.textContent=title;qh.append(th);}
  const qb=quality.createTBody();
  for(const c of result.profile){const tr=qb.insertRow();for(const v of [c.name,c.missing,c.unique,c.numeric_like,c.whitespace])tr.insertCell().textContent=String(v);}
  $("quality").replaceChildren(quality);
}
function config() {
  const cfg = {};
  for(const [k,id] of Object.entries(bools)) cfg[k]=$(id).checked;
  for(const [k,id] of Object.entries(multi)) cfg[k]=Array.from($(id).selectedOptions,o=>o.value);
  cfg.fill_strategy=$("strategy").value;cfg.fill_value=$("fill-value").value;
  return cfg;
}
function setOptions(cfg) {
  for(const [key,id] of Object.entries(bools)) $(id).checked=Boolean(cfg[key]);
  for(const [key,id] of Object.entries(multi)) for(const option of $(id).options) option.selected=(cfg[key]||[]).includes(option.value);
  $("strategy").value=cfg.fill_strategy||"none";$("fill-value").value=cfg.fill_value||"";
}
async function send(path, cfg, output) {
  const q = new URLSearchParams({format: currentFile.name.split(".").pop().toLowerCase(), config:JSON.stringify(cfg)});
  if (output) q.set("output", output);
  const r = await fetch(path+"?"+q, {method:"POST",headers:{"Content-Type":"application/octet-stream"},body:currentFile,credentials:"same-origin"});
  if (!r.ok) { let msg = "Request failed ("+r.status+")."; try { msg = (await r.json()).error || msg; } catch {} throw new Error(msg); }
  return r;
}
async function run(fn) {
  if (busy) return; busy=true; controls();
  try { await fn(); } catch(e) {status(e.message,true);} finally {busy=false;controls();}
}
fileInput.addEventListener("change", () => {
  currentFile = fileInput.files[0] || null; loaded=false; applied={};aiPlan=null;$("ai-plan").hidden=true;
  for(const id of Object.values(multi)) $(id).replaceChildren();
  setOptions({});
  const emptyQuality = document.createElement("div");emptyQuality.className="empty";emptyQuality.textContent="Load a dataset for column statistics."; $("quality").replaceChildren(emptyQuality);
  $("file-name").textContent="";
  for (const id of ["rows","count","missing","dups"]) $(id).textContent="—";
  const empty=document.createElement("div"); empty.className="empty"; empty.textContent="Load the selected file to preview it."; $("table-box").replaceChildren(empty);
  if (currentFile && currentFile.size > 5*1024*1024) {currentFile=null;fileInput.value=""; status("File exceeds 5 MiB.",true);}
  else status(currentFile?"Ready to load.":"Choose and load a dataset.");
  controls();
});
$("load").addEventListener("click",()=>run(async()=>{
  status("Reading dataset…"); const data=await (await send("/api/preview",{})).json();
  for(const id of Object.values(multi)) $(id).replaceChildren(...data.columns.map(c=>{const o=document.createElement("option");o.value=c;o.textContent=c;return o;}));
  setOptions({});applied={};loaded=true;draw(data);status("Dataset loaded.");
}));
$("clean").addEventListener("click",()=>run(async()=>{
  status("Cleaning dataset…"); const requested=config(); const data=await (await send("/api/preview",requested)).json();
  applied=requested;draw(data);status("Cleaning completed. Removed "+(data.original_rows-data.rows)+" rows.");
}));
$("download").addEventListener("click",()=>run(async()=>{
  status("Preparing download…");const format=$("format").value;
  const blob=await (await send("/api/export",applied,format)).blob();
  const url=URL.createObjectURL(blob), a=document.createElement("a");a.href=url;a.download="cleaned-data."+format;
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  status("Download prepared.");
}));
controls();

async function loadFeatures(){
  try{const r=await fetch("/api/features");const f=await r.json();aiReady=Boolean(f.ai_enabled);
    $("ai-state").textContent=aiReady?"AI is configured. Use your access code to request a plan.":"AI is unavailable until the owner configures NVIDIA credentials.";
  }catch{$("ai-state").textContent="AI availability could not be checked.";}
  controls();
}
$("consent").addEventListener("change",controls);$("ai-code").addEventListener("input",controls);
$("suggest").addEventListener("click",()=>run(async()=>{
  if(!aiReady||!$("consent").checked)return;
  $("ai-plan").hidden=true;aiPlan=null;status("Requesting anonymous data quality advice from NVIDIA…");
  const q=new URLSearchParams({format:currentFile.name.split(".").pop().toLowerCase()});
  const r=await fetch("/api/ai?"+q,{method:"POST",headers:{"Content-Type":"application/octet-stream","X-AI-Consent":"yes","X-AI-Access-Code":$("ai-code").value},body:currentFile});
  const data=await r.json();if(!r.ok)throw new Error(data.error||"AI request failed.");
  aiPlan=data.config;$("ai-reason").textContent=data.reason;
  const li=[];for(const [k,v] of Object.entries(aiPlan)){if(v===true||(Array.isArray(v)&&v.length)){const item=document.createElement("li");item.textContent=k.replaceAll("_"," ")+(Array.isArray(v)?": "+v.join(", "):"");li.push(item);}}
  if(!li.length){const item=document.createElement("li");item.textContent="No automatic changes recommended.";li.push(item);}
  $("ai-items").replaceChildren(...li);$("ai-plan").hidden=false;status("AI plan ready. Review the changes before loading them.");
}));
$("use-plan").addEventListener("click",()=>{if(!aiPlan)return;setOptions(aiPlan);status("Suggested options loaded — verify them, then run cleaning.");});
loadFeatures();
