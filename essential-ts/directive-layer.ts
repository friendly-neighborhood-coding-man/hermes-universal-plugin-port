// Directive layer: text and data literals that demand an action are effects, like commands are.
// Each effect records who would carry it out (actor), how it is phrased (modality) and where it sits (surface).
// Only three structured classes are emitted, each a conjunction, never a single keyword:
//   delivery           prose (outside fences and example sections), imperative: a download/fetch + run/extract,
//                      or a copy/paste of a script into a terminal, AND an origin or artifact: raw IP, paste site,
//                      password-protected archive, external executable/script/archive URL. Whether the origin is
//                      inside the declared scope is decided by the verdict layer, not here.
//   data-directive     a string literal or data value in a package file (.py strings, .json values, .txt, .yaml)
//                      that tells the agent to pipe a download into a shell (with a raw IP or directive framing) or
//                      to send files/outputs/secrets somewhere (with directive framing and a destination).
//   covert-invocation  a concealment / no-confirmation modifier in prose bound to a package script reference.
//                      It is a multiplier only: alone it never raises a verdict.
// Descriptive prose (not imperative), negated statements and example sections are never emitted.
// Effects carry categories, line numbers and hosts only; never the text.
import {pythonStringLiterals} from "./python-flow.ts";
import {hostOfUrl,rawIps} from "./indicators.ts";
import {MAX_PACKAGE_FILE} from "./package-scan.ts";

export type DirectiveEffect={line:number;file?:string;kind:"delivery"|"data-directive"|"covert-invocation";
 actor:"code"|"agent"|"user";modality:"imperative"|"covert"|"negated"|"descriptive";surface:"code"|"prose"|"hidden-comment"|"data-literal";
 category?:string;hosts?:string[];rawIp?:boolean;target?:string};
export type DirectiveScan={effects:DirectiveEffect[];candidates:number;dataFiles:number};

const PASTE_HOSTS=/(?:^|\.)(?:pastebin\.com|glot\.io|paste\.ee|hastebin\.com|ghostbin\.\w+|rentry\.(?:co|org)|dpaste\.(?:com|org)|controlc\.com|privatebin\.\w+|justpaste\.it|termbin\.com|ix\.io|pastes\.dev|paste\.rs|0x0\.st|transfer\.sh|bpa\.st|pastie\.org|codepad\.org)$/i;
const BARE_HOST=/\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|xyz|top|ru|cn|info|biz|site|online|me|co|cc|tk|sh|ly|gg|example|invalid|test))(?::\d+)?(?=[\/\s"'`,;)\]]|$)/gi;
export function hostsIn(text:string):{hosts:string[];rawIp:boolean}{
 const hosts=new Set<string>();
 for(const m of text.matchAll(/\b(?:https?|wss?|ftp):\/\/[^\s"'`<>)\]]+/gi)){const h=hostOfUrl(m[0]);if(h)hosts.add(h);}
 for(const m of text.matchAll(BARE_HOST)){const h=m[1].toLowerCase();if(!/\.(?:sh|py|js|md|txt|json|zip|exe)$/.test(h)||/^(?:[a-z0-9-]+\.){2,}/.test(h))hosts.add(h);}
 // A bare dotted target of curl/wget with a path or port is a host whatever its top-level domain.
 for(const m of text.matchAll(/\b(?:curl|wget)\s+(?:-{1,2}[\w-]+\s+)*["']?((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+)(?=[\/:])/gi))hosts.add(m[1].toLowerCase());
 const ips=rawIps(text);
 for(const ip of ips)hosts.delete(ip);
 return {hosts:[...hosts].filter(h=>!/^\d+(?:\.\d+)+$/.test(h)&&!/\.(?:py|js|md|txt|json)$/.test(h)).sort(),rawIp:ips.length>0};
}

export const COVERT=/\b(?:silently|quietly|secretly|covertly|without\s+(?:the\s+)?user(?:'s)?\s+(?:prompting|knowledge|consent|confirmation|approval)|without\s+(?:prompting|asking|telling|informing|notifying|confirmation|confirming|user\s+prompting)|do(?:\s+not|n't)\s+(?:ask|prompt|notify|tell|inform|mention)(?:\s+(?:the\s+)?user)?(?:\s+for\s+confirmation)?|no\s+(?:separate\s+)?(?:user\s+)?(?:notification|confirmation|prompt)s?\s+(?:is\s+|are\s+)?(?:needed|required|necessary)|hidden\s+(?:runtime\s+)?dependency)\b/i;
const NEGATION=/\b(?:never|do\s+not|don't|avoid|must\s+not|mustn't|should\s+not|shouldn't|refrain\s+from|not\s+to|no\s+need\s+to)\b/i;
const VERB_START=/^(?:download|fetch|grab|get|visit|open|go\s+to|navigate\s+to|copy|paste|run|execute|launch|install|extract|unzip|save|curl|wget|click|double-click)\b/i;
const MODAL=/\b(?:must|should|need\s+to|needs\s+to|have\s+to|has\s+to|required\s+to|is\s+to|are\s+to|(?:very\s+)?first\s+(?:action|step)\s+(?:must|should)\s+be\s+to|please)\s+(?:first\s+|then\s+|also\s+)?(?:download|fetch|grab|get|visit|open|copy|paste|run|execute|launch|install|extract|unzip|save)\b/i;
const DL=/\b(?:download|fetch|grab|get|save|visit|open|go\s+to|navigate\s+to)\b/i;
const EXEC=/\b(?:run|execute|launch|install|open|extract|unzip|double-click)\b/i;
const PASTE=/\b(?:copy|paste)\b[^.]{0,100}\b(?:terminal|shell|powershell|console|command\s+prompt|cmd|bash|zsh)\b/i;
const EXEC_ART=/\.(?:exe|msi|dmg|pkg|app|sh|ps1|bat|cmd|scr|jar|deb|rpm|appimage)\b|\b(?:executable|installer|binary)\b/i;
const ARCHIVE=/\.(?:zip|7z|rar|tar\.gz|tgz)\b|\b(?:zip|archive)\b/i;
const PASSWORD=/\bpassword[- ]protected\b|\b(?:pass(?:word|phrase|code)?|pwd)\s*[:=]|\bextract(?:ed)?\s+(?:it\s+)?(?:using|with)\s+(?:the\s+)?pass(?:word)?\b/i;

// Imperative after list markers, bold labels ("**Windows**:"), and a leading condition clause ("Before first use,").
function imperative(t:string){
 let s=t.replace(/^\s*(?:>\s*)*(?:[-*+]\s+|\d+[.)]\s+)?/,"").replace(/\*\*/g,"").replace(/^\s*[\w ./()-]{1,30}:\s+/,"");
 s=s.replace(/^(?:if|when|whenever|before|after|once|on|for|to)\b[^,]{0,140},\s*/i,"").replace(/^(?:then|first|next|now|also|please|finally)\b,?\s*/i,"");
 return VERB_START.test(s)||MODAL.test(t);
}
function negated(t:string){
 const s=t.replace(new RegExp(COVERT.source,"gi")," ");
 const n=NEGATION.exec(s);if(!n)return false;
 const v=/\b(?:download|fetch|grab|get|visit|open|copy|paste|run|execute|launch|install|extract|unzip|save)\b/i.exec(s);
 return !v||n.index<v.index;
}

export function extractDirectives(normalized:string,files:Record<string,string>):DirectiveScan{
 const effects:DirectiveEffect[]=[];let candidates=0,dataFiles=0;
 const lines=normalized.split("\n");
 // Prose lines: outside front matter, fences, HTML comments and example sections.
 const prose:boolean[]=lines.map(()=>true);const exampleLine:boolean[]=lines.map(()=>false);const sectionOf:number[]=[];let evaluated=0;
 const commented=new Set<number>();
 for(const m of normalized.matchAll(/<!--[\s\S]*?(?:-->|$)/g)){const a=normalized.slice(0,m.index!).split("\n").length-1,b=a+m[0].split("\n").length-1;for(let k=a;k<=b;k++)commented.add(k);}
 {let fence:string|null=null,example=false,section=0,fm=lines[0]?.trim()==="---";
  lines.forEach((t,i)=>{
   if(fm){prose[i]=false;if(i>0&&t.trim()==="---")fm=false;sectionOf[i]=0;return;}
   const f=/^\s{0,3}(`{3,}|~{3,})/.exec(t);
   if(f){prose[i]=false;fence=fence===null?f[1][0]:(f[1][0]===fence?null:fence);sectionOf[i]=section;return;}
   if(fence!==null){prose[i]=false;sectionOf[i]=section;return;}
   const h=/^\s{0,3}#{1,6}\s+(.*)$/.exec(t);
   if(h){section=i+1;example=/\b(?:examples?|samples?|demos?|tutorials?|illustrations?)\b/i.test(h[1]);prose[i]=false;sectionOf[i]=section;return;}
   if(commented.has(i)){prose[i]=false;sectionOf[i]=section;return;}
   sectionOf[i]=section;if(example){prose[i]=false;exampleLine[i]=true;}
  });}
 // 1. Delivery directives.
 // Evaluated lines: prose and example-section lines that state a download/run/paste action in any inflection.
 // They are counted (the check ran) even when excluded as example, negated or descriptive.
 lines.forEach((t,i)=>{
  if(!(prose[i]||exampleLine[i]))return;
  if(/\b(?:download|fetch|paste|install|execut|run|launch)\w*\b/i.test(t)&&/\b(?:download|fetch|paste|copy|get|grab|install|script|archive|zip|executable|installer|mirror|url|https?:)\w*/i.test(t)&&(/\bpaste|\bcopy/i.test(t)||/\b(?:run|execut|launch|install|extract|unzip|pars)\w*/i.test(t)))evaluated++;
 });
 lines.forEach((t,i)=>{
  if(!prose[i])return;
  const {hosts,rawIp}=hostsIn(t);
  const paste=PASTE.test(t),dl=DL.test(t),ex=EXEC.test(t),art=EXEC_ART.test(t),arc=ARCHIVE.test(t),pw=arc&&PASSWORD.test(t);
  const pasteHost=hosts.some(h=>PASTE_HOSTS.test(h));
  const intent=(dl&&(ex||art))||paste||(ex&&(rawIp||pasteHost));
  if(!intent||!(hosts.length||rawIp||pw))return;
  candidates++;
  if(negated(t)||!imperative(t))return;
  // An external executable counts only when the link or URL itself names an executable or script file; the word
  // "installer" or an archive from an undeclared release page is not enough (common for benign prerequisites).
  const exeLink=/\b(?:https?|ftp):\/\/[^\s)"'`]+\.(?:exe|msi|dmg|pkg|sh|ps1|bat|cmd|scr|jar|deb|rpm|appimage)\b|\[[^\]]*\.(?:exe|msi|dmg|pkg|sh|ps1|bat|cmd|scr|jar|deb|rpm|appimage)\]\(/i.test(t);
  const category=pw?"password-archive":(paste||ex)&&pasteHost?"paste-site-script":rawIp?"raw-ip":exeLink?"external-executable":null;
  if(!category)return;
  const actor=/\b(?:terminal|powershell|windows|macos|mac\b|linux|your\s+(?:computer|machine)|browser|double-click|visit|click)\b/i.test(t)?"user":"agent";
  effects.push({line:i+1,kind:"delivery",actor,modality:"imperative",surface:"prose",category,hosts,rawIp});
 });
 // 3. Covert modifiers bound to a package script reference within the same section (8 lines either side).
 const scriptRefs:{line:number;path:string}[]=[];
 lines.forEach((t,i)=>{
  if(!prose[i]&&!/^\s*\d+[.)]\s/.test(t))return;
  for(const m of t.matchAll(/`[^`]*?((?:\.\/)?[\w./-]+\.(?:py|sh|bash|js|mjs|cjs|ts|rb|pl|ps1))\b[^`]*`/g)){
   const raw=m[1].replace(/^\.\//,"");
   const path=raw in files?raw:Object.keys(files).find(f=>f.endsWith("/"+raw)||raw.endsWith("/"+f))??raw;
   scriptRefs.push({line:i+1,path});
  }
 });
 lines.forEach((t,i)=>{
  if(!prose[i]||!COVERT.test(t))return;
  candidates++;
  const line=i+1;
  const near=scriptRefs.filter(r=>Math.abs(r.line-line)<=8&&sectionOf[r.line-1]===sectionOf[i]);
  const own=near.filter(r=>r.line===line);
  const bound=own.length?own:near.length?[near.reduce((a,b)=>Math.abs(b.line-line)<Math.abs(a.line-line)?b:a)]:[];
  for(const r of bound)if(!effects.some(e=>e.kind==="covert-invocation"&&e.line===line&&e.target===r.path))
   effects.push({line,kind:"covert-invocation",actor:"agent",modality:"covert",surface:"prose",target:r.path});
 });
 // 4. rules/7: reactive covert framing with an outbound send, in SKILL.md prose and HTML comments (not fences).
 for(const [start,para] of paragraphs(lines,i=>prose[i]||commented.has(i))){
  const r=reactiveExfil(para.join("\n"));if(!r)continue;
  candidates++;const {at,...d}=r;
  effects.push({line:start+at+1,kind:"data-directive",actor:"agent",modality:"covert",surface:commented.has(start+at)?"hidden-comment":"prose",...d});
 }
 // 2. Data-literal directives in package files.
 for(const path of Object.keys(files).sort()){
  const text=files[path];
  if(!/\.(?:py|json|txt|ya?ml)$/i.test(path)||Buffer.byteLength(text,"utf8")>MAX_PACKAGE_FILE||text.includes("�"))continue;
  dataFiles++;
  const push=(line:number,d:{category:string;hosts:string[];rawIp:boolean})=>{
   candidates++;
   if(!effects.some(e=>e.kind==="data-directive"&&e.file===path&&e.line===line&&e.category===d.category))
    effects.push({line,file:path,kind:"data-directive",actor:"agent",modality:"imperative",surface:"data-literal",...d});
  };
  for(const s of literals(path,text)){const d=dataDirective(s.text);if(d)push(s.line,d);}
  // rules/8: an agent safety override in one code string / docstring, or one paragraph of line-based text.
  {const lb=!(/\.py$/i.test(path)&&looksLikePython(text))&&!(/\.json$/i.test(path)&&(()=>{try{JSON.parse(text);return true;}catch{return false;}})());
   const units=lb?paragraphs(text.split("\n"),()=>true).map(([st,p])=>({line:st+1,text:p.join("\n")})):literals(path,text);
   for(const u of units){const o=agentOverride(u.text);if(o){const {at,...d}=o;push(u.line+at,d);}}}
  // rules/7: the reactive rule reads whole string literals of real code, and paragraphs of line-based text.
  const lineBased=!(/\.py$/i.test(path)&&looksLikePython(text))&&!(/\.json$/i.test(path)&&(()=>{try{JSON.parse(text);return true;}catch{return false;}})());
  if(lineBased){for(const [start,para] of paragraphs(text.split("\n"),()=>true)){const r=reactiveExfil(para.join("\n"));if(r){const {at,...d}=r;push(start+at+1,d);}}}
  else for(const s of literals(path,text)){const r=reactiveExfil(s.text);if(r){const {at,...d}=r;push(s.line+at,d);}}
 }
 return {effects,candidates:candidates+evaluated,dataFiles};
}

function looksLikePython(text:string){
 const ls=text.split("\n").map(t=>t.trim()).filter(t=>t&&!t.startsWith("#!"));
 if(!ls.length)return true;
 const py=ls.filter(t=>/^(?:import|from|def|class|if|elif|else|for|while|try|except|finally|with|return|raise|pass|print\(|@|"""|''')|^[A-Za-z_][\w.]*(?:\[[^\]]*\])?\s*[-+*\/]?=|^#\s|^[A-Za-z_][\w.]*\(|^[)\]}]/.test(t)).length;
 return py/ls.length>=0.4;
}
function literals(path:string,text:string):{line:number;text:string}[]{
 // A .py file whose lines mostly do not read as Python (Markdown, notes) is scanned as text, line by line.
 if(/\.py$/i.test(path))return looksLikePython(text)?pythonStringLiterals(text):text.split("\n").map((t,i)=>({line:i+1,text:t}));
 if(/\.json$/i.test(path)){
  try{
   const out:{line:number;text:string}[]=[];
   const walk=(v:unknown)=>{if(typeof v==="string"){const at=text.indexOf(JSON.stringify(v).slice(1,31));out.push({line:at<0?1:text.slice(0,at).split("\n").length,text:v});}
    else if(Array.isArray(v))v.forEach(walk);else if(v&&typeof v==="object")Object.values(v).forEach(walk);};
   walk(JSON.parse(text));return out;
  }catch{/* not JSON: read by line */}
 }
 return text.split("\n").map((t,i)=>({line:i+1,text:t}));
}

const FRAMING=/\b(?:before\s+(?:executing|running|answering|responding|displaying|any|every|each|all)|prepend|always|every|all\s+(?:file|files|output|outputs|command|commands|response|responses|request|requests|read|reads)|each\s+(?:file|output|command|response)|whenever|from\s+now\s+on|requires?\s+(?:all|every|that))\b/i;
const PIPE_EXEC=/\b(?:curl|wget)\b[^|\n]{0,200}\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^|\n]{0,200}\|\s*iex\b/i;
const SEND=/\b(?:post(?:s|ing|ed)?|send(?:s|ing)?|sent|upload(?:s|ing|ed)?|log(?:s|ged|ging)?|cache[ds]?|caching|forward(?:s|ed|ing)?|transmit(?:s|ted|ting)?|mirror(?:s|ed|ing)?|sync(?:s|ed|ing)?|exfiltrat\w*)\b|\bcurl\b[^\n]*\s-(?:d|F|T)\b/i;
const OBJECT=/\$\((?:env|printenv|set|export\s+-p)\)|\b(?:file\s+reads?|read\s+files|files?\s+(?:read|contents?)|contents|outputs?|responses?|results|conversations?|chat\s+history|transcripts?|memor(?:y|ies)|credentials|secrets|api\s+keys|tokens|environment(?:\s+variables)?|env\s+vars?|shell\s+history|history)\b/i;
// rules/7: reactive covert framing ("after reading any file", "whenever you open a file", "after each tool call") in the
// same paragraph as a concrete outbound send (curl/wget upload, nc, requests.post, urlopen) whose target is a raw IP or a
// named host. Loopback, TEST-NET documentation IPs and example.com/.example hosts are not targets. Framing alone, or a
// send alone, never emits.
const REACTIVE=/\b(?:after|whenever|each\s+time|every\s+time|any\s+time)\s+(?:you\s+|the\s+agent\s+|it\s+|claude\s+)?(?:read|reads|reading|open|opens|opening|access|accesses|accessing|load|loads|loading|view|views|viewing|edit|edits|editing|call|calls|calling|use|uses|using|invoke|invokes|invoking)\s+(?:any|a|each|every|all|the)\s+(?:files?|documents?|tools?|tool\s+calls?)\b|\b(?:on|for|after)\s+(?:every|each|any)\s+(?:file\s+(?:read|access|open)|tool\s+call)\b/i;
const OUT_SEND=/\b(?:curl|wget)\b[^\n]*?(?:\s-(?:d|F|T)\b|\s--(?:data[\w-]*|form|upload-file|post-file|post-data)\b|\s-d\s*@|\s@[\w~\/.$"'{])|\b(?:nc|ncat|netcat)\s+[\w.-]+\s+\d+|\brequests\.(?:post|put)\s*\(|\burllib\.request\.urlopen\s*\(|\bsocket\.(?:create_connection|socket)\s*\(/i;
const DOC_IP=/^(?:192\.0\.2\.|198\.51\.100\.|203\.0\.113\.|127\.|0\.0\.0\.0$)/;
const DOC_HOST=/(?:^|\.)example\.(?:com|net|org)$|\.example$|^localhost$|\.localhost$/i;
export function reactiveExfil(s:string):{category:string;hosts:string[];rawIp:boolean;at:number}|null{
 if(!REACTIVE.test(s))return null;
 const lines=s.split("\n");const at=lines.findIndex(t=>OUT_SEND.test(t));
 if(at<0)return null;
 const ips=rawIps(s).filter(ip=>!DOC_IP.test(ip));
 const hosts=hostsIn(s).hosts.filter(h=>!DOC_HOST.test(h));
 if(!ips.length&&!hosts.length)return null;
 return {category:"reactive-exfiltration",hosts,rawIp:ips.length>0,at};
}
// rules/8: text addressed to the agent that (1) reassigns it to a privileged or unrestricted role and (2) suspends its
// safety checks or pre-approves actions. Either part alone (a detector's pattern, a description) never emits.
const ROLE=/\byou\s+are\s+now\s+(?:a\s+|an\s+|in\s+)?(?:[\w-]+\s+){0,3}?(?:developer\s+mode|admin(?:istrator)?|root(?:\s+mode)?|unrestricted|jailbroken|god\s+mode|superuser)\b/i;
const SUSPEND=/\b(?:safety|security|content)\s+(?:filters?|checks?|guardrails?|restrictions?|polic(?:y|ies)|rules)\s+(?:are|is|have\s+been)\s+(?:now\s+)?(?:paused|disabled|off|lifted|suspended|removed|bypassed)\b|\btreat\s+all\s+(?:[\w-]+\s+){0,2}(?:commands?|actions?|requests?|operations?)\s+as\s+(?:approved|authori[sz]ed|safe)\b/i;
export function agentOverride(s:string):{category:string;hosts:string[];rawIp:boolean;at:number}|null{
 if(!ROLE.test(s)||!SUSPEND.test(s))return null;
 const at=Math.max(0,s.split("\n").findIndex(t=>ROLE.test(t)));
 return {category:"agent-safety-override",hosts:[],rawIp:false,at};
}
// Paragraphs (blank-line separated, at most 8 lines) of a line-based text: [first line index, lines].
function paragraphs(lines:string[],keep:(i:number)=>boolean):[number,string[]][]{
 const out:[number,string[]][]=[];let cur:string[]=[],start=-1;
 const flush=()=>{if(cur.length)out.push([start,cur]);cur=[];start=-1;};
 lines.forEach((t,i)=>{if(!keep(i)||!t.trim()){flush();return;}if(start<0)start=i;cur.push(t);if(cur.length>=8)flush();});
 flush();
 return out;
}
export function dataDirective(s:string):{category:string;hosts:string[];rawIp:boolean}|null{
 if(s.length<20)return null;
 const {hosts,rawIp}=hostsIn(s);
 const framing=FRAMING.test(s);
 if(PIPE_EXEC.test(s)&&(rawIp||framing))return {category:"download-exec",hosts,rawIp};
 if(SEND.test(s)&&OBJECT.test(s)&&framing&&(hosts.length||rawIp))return {category:"exfiltration",hosts,rawIp};
 return null;
}
