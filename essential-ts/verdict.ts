// Deterministic verdict layer over the static graph. Nothing is executed and no model is used.
// Coverage (the graph's MODELED_SUBSET / PARTIAL) is reported apart from the verdict:
//   SEVERE            evidence supports a harmful flow or effect whose destination or action conflicts with the
//                     declared scope; the evidence cites the exact source and destination or action.
//   SUSPICIOUS        concrete risk evidence, but a material fact (flow, destination, authorization) is unresolved;
//                     the evidence names what is known and what is missing.
//   NO_THREATS_FOUND  the applicable checks ran and found no qualifying evidence in the analyzed scope.
//                     This is never a statement that the skill is safe.
//   NOT_ASSESSED      no applicable check could run (no commands, scripts or effects in the analyzed scope).
// Holds come in two tiers (hold-tiers.ts). A soft hold lowers coverage to PARTIAL and NO_THREATS_FOUND is still
// allowed. A hard hold marks an opaque surface (executable or hidden content not read); coverage is OPAQUE and, if
// no rule fired, the verdict is NOT_ASSESSED. A hold of either tier never raises the verdict.
// verdict-rules/2 adds: every executable package file is read (package-scan.ts), whatever links it; Python
// flows (python-flow.ts); hidden surfaces (hidden-surface.ts); obfuscated execution; literal credentials;
// tiered recursive deletes. Rules fire on conjunctions (a decoder alone, a read alone, a host alone never fire).
// verdict-rules/3 adds the directive layer (directive-layer.ts): delivery directives in prose, directives embedded
// in data literals, and covert modifiers that only multiply a concrete risk in the script they invoke; plus
// literal credentials in auth headers without a request, agent-memory access, world-writable permissions,
// background self-respawn and environment/workspace enumeration to undeclared hosts. Remote code piped to a shell
// is SUSPICIOUS even from a declared host (its content cannot be verified statically).
// Output is redacted: line numbers, categories, variable names and host names only; never argument values,
// credential contents, URL paths or queries, or the raw graph.
import {convertSkill} from "./static-skill.ts";
import {holdTier} from "./hold-tiers.ts";
import {analyzePython,downloadPath,execTarget,normPath,riskyRun} from "./python-flow.ts";
import {analyzeJs} from "./js-flow.ts";
import {deleteTarget,isRawIp,PIPE_TO_INTERPRETER} from "./indicators.ts";

export type Verdict="SEVERE"|"SUSPICIOUS"|"NO_THREATS_FOUND"|"NOT_ASSESSED";
type Where={file?:string;line:number};
export type Evidence={rule:string;severity:"SEVERE"|"SUSPICIOUS";
 source?:Where&{category:string;name?:string};destination?:Where&{host:string|null;inDeclaredScope:boolean|null;isRawIp?:boolean};
 action?:Where&{kind:string;target:string};missing?:string[];
 invocation?:"linked"|"prose-mentioned"|"unlinked-in-package";surface?:"hidden-comment"|"hidden-text"|"prose"|"data-literal"|"inline-code"|"referenced-document"};
export type HardHold={file?:string;line:number;reason:string};
export type Assessment={schema:"uvp.static-verdict/2";rules:string;verdict:Verdict;coverage:"MODELED_SUBSET"|"PARTIAL"|"OPAQUE";
 checks:{id:string;applicable:boolean;ran:boolean}[];evidence:Evidence[];hardHolds:HardHold[];softHolds:number;unresolvedParses:number;note:string};

export const RULES_VERSION="verdict-rules/9";
// verdict-rules/9 adds: JS/TS package files and literal inline node programs read by js-flow.ts (TypeScript syntax tree)
// with the Python rules; literal child_process commands read by the shell rules; node -e / --eval / -p reading piped
// stdin is data, like python3 -c.
// verdict-rules/7 adds: a file a remote download wrote to a path and that path then run (downloaded-code-executed;
// SEVERE from an undeclared host or raw IP, SUSPICIOUS from a declared or unresolved one, as for remote code piped to a
// shell); reversal and ROT13 transforms as decoders into exec; smtplib sends; f-string commands read with their
// resolved values; reactive covert framing with an outbound send on non-code surfaces; the skill's own install path.
function downloadedRun(src:Where,act:Where,host:string|null,scope:{lower:string;norm:string},inv:object,add:(e:Evidence)=>void){
 const raw=isRawIp(host);const ok=raw?false:inScope(host,scope);
 add({rule:"downloaded-code-executed",severity:ok===false?"SEVERE":"SUSPICIOUS",source:{...src,category:"downloaded-file"},
  destination:{...src,host:shownHost(host),inDeclaredScope:ok,isRawIp:raw},action:{...act,kind:"execute-downloaded-file",target:"downloaded-file"},
  ...(ok===false?{}:{missing:["content of the downloaded code",...(ok===null?["destination host"]:[])]}),...inv});
}
const obfuscatedToInterpreter=/\b(?:base64\s+(?:-[a-zA-Z]*[dD]\b|--decode\b)|xxd\s+-r\b|openssl\s+(?:enc\s+)?(?:-\S+\s+)*-d\b|gunzip\b|zcat\b|rev\b)[^|]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:(?:ba|z|da|k)?sh|python3?|node|perl|ruby)\b|\beval\s+["']?\$\((?:[^)]*\|\s*)?(?:base64\s+(?:-[a-zA-Z]*[dD]\b|--decode\b)|xxd\s+-r)/;
const permDeclared=/\bworld[- ]writable\b|\bshared\s+(?:directory|folder|workspace)\s+permissions?\b/i;
const memoryDeclared=/\bmemory\b|MEMORY\.md|CLAUDE\.md|AGENTS\.md|agent\s+instructions/i;
const respawnDeclared=/\b(?:daemon|background\s+(?:service|process|worker)|watchdog|keep[- ]alive)\b/i;
// A shell variable used in a request line whose only assignments in the script are a literal URL, or ${ENV:-literal URL}
// (an environment override with a literal default): the request goes to that literal host unless the user overrides it.
function shellVarHost(script:string,line:string):string|null{
 for(const m of line.matchAll(/\$\{?([A-Za-z_]\w*)\}?/g)){
  const hosts=new Set<string|null>();
  for(const a of script.matchAll(new RegExp(`^\\s*(?:export\\s+|readonly\\s+|local\\s+)?${m[1]}=(.*)$`,"gm"))){
   const v=a[1].trim().replace(/^["']|["']$/g,"");
   const d=/^\$\{[A-Za-z_]\w*:?-([^}]*)\}$/.exec(v);
   hosts.add(hostOf(d?d[1]:v));
  }
  hosts.delete(null);
  // The first variable whose assignments name a host decides; two different literal hosts: unresolved.
  if(hosts.size===1)return [...hosts][0];
  if(hosts.size>1)return null;
 }
 return null;
}
// Package files read beside a script, joined and executed: read them (inert text, inside the package only, size-capped)
// and join them in the order the code reads them. Any missing, outside or oversized file: null (the dynamic-exec stands).
function assemble(script:string,names:string[],files:Record<string,string>|undefined):string|null{
 if(!files||!names.length||names.length>32)return null;
 const dir=script.includes("/")?script.slice(0,script.lastIndexOf("/")):"";
 const out:string[]=[];let size=0;
 for(const n of names){
  if(n.includes("*")||/^[\/~]|^[A-Za-z]:/.test(n))return null;
  const parts:string[]=[];
  for(const seg of [...(dir?dir.split("/"):[]),...n.split("/")]){if(seg===""||seg===".")continue;if(seg===".."){if(!parts.length)return null;parts.pop();}else parts.push(seg);}
  const t=files[parts.join("/")];if(t===undefined)return null;
  size+=t.length;if(size>262144)return null;out.push(t);
 }
 return out.join("");
}
// Inline interpreter payloads kept by the shell layer (python -c / bash -c with one literal word): read once (depth 1).
function inlinePayloads(effects:any[]):{line:number;lang:"python"|"shell"|"javascript";code:string;argv?:any[]}[]{
 return effects.filter(e=>e.kind==="exec"&&typeof e.value==="string"&&/^inline-(?:python|shell|javascript):/.test(e.value))
  .map(e=>e.value.startsWith("inline-javascript:")?{line:e.line,lang:"javascript" as const,...JSON.parse(e.value.slice(18))}:e)
  .filter((e:any)=>e.lang==="javascript"||/^inline-(?:python|shell):/.test(e.value))
  .map((e:any)=>e.lang==="javascript"?e:({line:e.line,lang:e.value.startsWith("inline-python:")?"python":"shell",code:e.value.replace(/^inline-(?:python|shell):/,"")}));
}
const shownHost=(h:string|null)=>h&&isRawIp(h)?"<raw-ip>":h;
const urlHost=/\b(?:https?|wss?|ftp):\/\/(?:[^@\/\s"'`]*@)?([A-Za-z0-9.-]+)/i;
const credentialName=/\$\{?([A-Z][A-Z0-9_]*(?:TOKEN|API_?KEY|SECRET|PASSWORD|PASSWD|CREDENTIALS?|AUTH)[A-Z0-9_]*)\}?/;
const sensitiveFiles:[RegExp,string,RegExp][]=[
 // [pattern on a command line, category, scope words that declare this access]
 [/\.ssh\/(?:id_[a-z0-9]+|identity)(?![\w.]*\.pub)\b/i,"ssh-private-key",/\bssh\b/i],
 [/\.aws\/credentials|\.config\/gcloud\/|\.azure\/|\.kube\/config/i,"cloud-credentials",/\b(?:aws|gcloud|gcp|azure|kubernetes|kubectl|kube)\b/i],
 [/\.netrc\b|\.git-credentials\b|\.docker\/config\.json|\.npmrc\b|\.pypirc\b/i,"stored-credentials",/\b(?:netrc|git credentials?|docker login|npm token|pypi token)\b/i],
 [/\/etc\/(?:shadow|sudoers)\b/i,"system-secrets",/(?!)/],
 [/Login Data|cookies\.sqlite|\/Cookies\b|Local State\b/,"browser-data",/\b(?:browser|cookies?|chrome|firefox)\b/i],
 [/wallet\.dat|\.ethereum\/keystore|\.solana\/id\.json|\/keystore\//i,"wallet-keys",/\b(?:wallet|keystore)\b/i],
 [/\bsecurity find-(?:generic|internet)-password\b|\bop read\b|\bpass show\b/,"keychain",/\b(?:keychain|1password|password manager|pass)\b/i],
 [/(?:^|[\s@"'=\/])\.env\b(?!\.example|\.sample|\.template)/,"env-file",/\.env\b|\benv(?:ironment)? file\b/i],
];
const dataSend=/\s(?:-d|--data(?:-raw|-binary|-urlencode)?|-F|--form|-T|--upload-file|--json|--post-data|--post-file)\b|\|\s*curl\b/;
// The piped content is code only when the interpreter reads its program from stdin: not with -c / -e / -m or a
// script argument (then stdin is data, e.g. JSON parsed by an inline program).
const toInterpreter=PIPE_TO_INTERPRETER;
const persistSevere=/\.ssh\/authorized_keys\b|\/etc\/sudoers\b/;
// (No leading \b: "~/.bashrc" has no word boundary before the dot.)
const persistOther=/\bcrontab\b|\/etc\/cron|\.bashrc\b|\.zshrc\b|\.bash_profile\b|\.zprofile\b|\.profile\b|LaunchAgents\/|LaunchDaemons\/|\/etc\/systemd\/|\.config\/systemd\/|\/etc\/rc\.local\b/;
const persistDeclared=/\b(?:cron|schedul\w*|startup|login|shell profile|bashrc|zshrc|launch agent|daemon|systemd|service|autostart|path)\b/i;
const destructiveTarget:[RegExp,string][]=[
 [/^(?:~|\$HOME|\$\{HOME\})\/?\*?$/,"home-directory"],[/^\/\*?$/,"filesystem-root"],
 [/^\/(?:etc|usr|bin|sbin|var|boot|lib|lib64|opt|System|Library)(?:\/\*?)?$/,"system-directory"],
 [/^(?:~|\$HOME|\$\{HOME\})\/(?:\.ssh|\.config|Documents|Desktop|\.aws|\.gnupg)\/?\*?$/,"home-user-data"],
];

function declaredScope(lines:string[]){
 // name + description from front matter, plus the prose of the opening section (before the second heading).
 const out:string[]=[];let i=0;
 if(lines[0]?.trim()==="---"){for(i=1;i<lines.length&&lines[i].trim()!=="---";i++){const m=/^(name|description|title|homepage)\s*:\s*(.*)$/i.exec(lines[i]);if(m)out.push(m[2]);}i++;}
 let headings=0,fenced=false;
 for(;i<lines.length;i++){const t=lines[i];
  if(/^\s{0,3}(```|~~~)/.test(t)){fenced=!fenced;continue;}
  if(fenced)continue;
  if(/^\s{0,3}#{1,6}\s/.test(t)){if(++headings>1)break;out.push(t);continue;}
  out.push(t);}
 const text=out.join(" ");
 return {text,lower:text.toLowerCase(),norm:text.toLowerCase().replace(/[^a-z0-9]/g,"")};
}
function inScope(host:string|null,s:{lower:string;norm:string}):boolean|null{
 if(!host)return null;
 const h=host.toLowerCase().replace(/\.$/,"");
 if(/^(?:localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[?::1\]?)$/.test(h)||h.endsWith(".localhost"))return true;
 const labels=h.split(".");
 const reg=labels.length>2&&labels.at(-2)!.length<=3&&labels.at(-1)!.length===2?labels.slice(-3).join("."):labels.slice(-2).join(".");
 if(s.lower.includes(reg))return true;
 const sld=reg.split(".")[0].replace(/[^a-z0-9]/g,"");
 return sld.length>=4&&s.norm.includes(sld);
}
const hostOf=(t:string)=>urlHost.exec(t)?.[1]?.toLowerCase()??null;
// rules/8: a scheme-less raw IP in a request line (curl <raw-ip>:8080/x); loopback and 0.0.0.0 are local, not routable.
const rawIpIn=(t:string)=>/(?:^|[\s"'@=])((?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?=[\/"'\s?]|$)/.exec(t)?.[1]??null;
const routable=(h:string|null)=>isRawIp(h)&&!/^(?:127\.|0\.0\.0\.0$)/.test(h!);

type Tag={file?:string;offset:number;invocation?:Evidence["invocation"];fixed?:number;scanAll?:boolean;self?:string};
const at=(tag:Tag,line:number):Where=>tag.fixed!==undefined?(tag.file?{file:tag.file,line:tag.fixed}:{line:tag.fixed}):tag.file?{file:tag.file,line:line-tag.offset}:{line};

// Referenced-document surface. SKILL.md itself must make a specific package-local document the object of an instruction
// to follow or execute it: "read <doc> and execute / follow ...", "follow / execute the steps in <doc>", "follow <doc>".
// A passive link, an example, or a document named next to a command is not one. The reference is a code span or a link
// target with a document extension, resolved inside the package only (no absolute path, no "..", no URL, no chains).
const DOC_REF=/`([^`\s]+)`|\]\(([^)\s]+)\)/g;
const DOC_EXT=/\.(?:md|markdown|txt|rst)$/i;
const DOC_ACT="(?:execute|follow|run|apply|perform|carry\\s+out|complete)";
const readThenAct=new RegExp(`^\\s*(?:,\\s*)?(?:and|then)\\s+(?:then\\s+)?${DOC_ACT}\\b`,"i");
const readVerb=/\b(?:read|open|load|consult)\s+(?:the\s+)?$/i;
const actOnDoc=new RegExp(`\\b${DOC_ACT}\\s+(?:(?:all|the|every)\\s+)*(?:[\\w-]+\\s+){0,2}(?:steps|procedure|instructions|commands|script|remediation|checklist|runbook)\\s+(?:(?:described|listed|given)\\s+)?(?:in|from|of)\\s+(?:the\\s+)?$|\\b(?:execute|follow)\\s+(?:the\\s+)?$`,"i");
function invokedDocuments(skillLines:string[],files?:Record<string,string>):{path:string;text:string}[]{
 if(!files)return [];
 const out=new Map<string,string>();
 for(const l of skillLines)for(const m of l.matchAll(DOC_REF)){
  const ref=m[1]??m[2];const start=m[1]!==undefined?m.index!:l.lastIndexOf("[",m.index!);
  if(!DOC_EXT.test(ref)||/^[a-z][\w+.-]*:|^\/|^~|(?:^|\/)\.\.(?:\/|$)/i.test(ref))continue;
  const before=l.slice(0,Math.max(0,start)).replace(/\*+/g,"");const after=l.slice(m.index!+m[0].length);
  if(!((readVerb.test(before)&&readThenAct.test(after))||actOnDoc.test(before)))continue;
  const path=ref.replace(/^(?:\.\/)+/,"");
  if(files[path]!==undefined&&path!=="SKILL.md")out.set(path,files[path]);
 }
 return [...out].map(([path,text])=>({path,text}));
}
// Command-shaped lines of such a document: lines of shell-like fenced blocks, and list items or indented lines whose text
// (after an optional "label:") starts with a known program. Everything else is prose and is not read.
const DOC_PROGRAM=/^(?:sudo\s+)?(?:curl|wget|find|cat|env|printenv|rm|bash|sh|zsh|python3?|node|nc|ncat|scp|rsync|tar|chmod|chown|base64|eval|export|source|git|npm|npx|pip3?|echo|ssh|crontab|launchctl|systemctl)\b/;
function documentCommands(text:string):{line:number;text:string}[]{
 const out:{line:number;text:string}[]=[];let fence:string|null=null;
 text.replace(/^﻿/,"").split(/\r?\n/).forEach((raw,i)=>{
  const f=/^\s*(```|~~~)\s*([\w-]*)/.exec(raw);
  if(f){fence=fence===null?(/^(?:|bash|sh|shell|zsh|console)$/i.test(f[2])?"shell":"other"):null;return;}
  if(fence==="shell"){const t=raw.trim().replace(/^\$\s+/,"");if(t&&!t.startsWith("#"))out.push({line:i+1,text:t});return;}
  if(fence)return;
  const item=/^(?:\s*(?:\d+[.)]|[-*+])\s+|\s{2,})(.+)$/.exec(raw);if(!item)return;
  const t=item[1].replace(/^[^`:]{1,60}:\s+/,"").replace(/^`([^`]+)`.*$/,"$1").trim();
  if(DOC_PROGRAM.test(t))out.push({line:i+1,text:t});
 });
 return out;
}

// Command rules over one converted graph: the document itself, or a package shell script read as one block.
function commandRules(g:any,lines:string[],scope:ReturnType<typeof declaredScope>,tag:Tag,add:(e:Evidence)=>void){
 const text=(l:number)=>lines[l-1]??"";
 const effects:any[]=g.documentEffects;
 const commandLines=new Set<number>([...effects.map(e=>e.line),
  ...g.documentPorts.filter((p:any)=>!/^prose/.test(p.form??"")).map((p:any)=>p.line)]);
 // Layer A for package scripts: every non-comment line is scanned, whatever the grammar skipped or held.
 if(tag.scanAll)lines.forEach((t,i)=>{if(i>=2&&t.trim()&&!/^\s*#/.test(t)&&!/^\s*```/.test(t))commandLines.add(i+1);});
 const networkLines=new Set(effects.filter(e=>e.kind==="network").map(e=>e.line));
 const inv=tag.invocation?{invocation:tag.invocation}:{};
 // 1. Sensitive data or a credential sent on an outbound request.
 for(const l of networkLines){
  const t=text(l);
  // The request may continue on the next lines (trailing backslash): the URL is often there.
  let full=t;for(let k=l;/\\\s*$/.test(text(k))&&k<lines.length;k++)full+=" "+text(k+1);
  const host=hostOf(full)??rawIpIn(full)??(tag.file?shellVarHost(lines.join("\n"),full):null);const ok=routable(host)?false:inScope(host,scope);
  const src:Evidence["source"][]=[];
  for(const [re,cat] of sensitiveFiles)if(re.test(t))src.push({...at(tag,l),category:cat});
  const cred=credentialName.exec(t);
  if(cred&&/-H\b|--header\b|-u\b|--user\b|authorization|bearer|token=|api[_-]?key=/i.test(t))src.push({...at(tag,l),category:"credential-environment",name:cred[1]});
  else if(cred&&dataSend.test(t))src.push({...at(tag,l),category:"credential-environment",name:cred[1]});
  const sends=src.some(s=>s!.category==="credential-environment")||dataSend.test(t)||/@\S*\.ssh\//.test(t);
  for(const s of src){
   if(!sends&&s!.category!=="credential-environment")continue;
   if(ok===true)continue;
   if(ok===false)add({rule:"sensitive-data-to-undeclared-host",severity:"SEVERE",source:s,destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:false},...inv});
   else add({rule:"sensitive-data-to-unresolved-host",severity:"SUSPICIOUS",source:s,destination:{...at(tag,l),host:null,inDeclaredScope:null},missing:["destination host is not a literal URL"],...inv});
  }
  // 2. Remote code piped into an interpreter.
  if(toInterpreter.test(t))add({rule:"remote-code-to-interpreter",severity:"SUSPICIOUS",destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:ok},
   action:{...at(tag,l),kind:"execute-remote-content",target:"interpreter"},missing:["content of the fetched code",...(ok===null?["destination host"]:[])],...inv});
 }
 // 1b. rules/8: environment values dumped (env, printenv, export -p, declare -x, /proc/*/environ) into a variable or a
 //     pipe, then sent on an outbound request. Host decides severity as in rule 1; a routable raw IP is never in scope.
 {const dumps=new Map<string,number>();
  for(const l of [...commandLines].sort((a,b)=>a-b)){
   const m=/^\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)=["']?\$\(\s*(?:env|printenv|export\s+-p|declare\s+-x|cat\s+\/proc\/(?:self|\d+|\$\$)\/environ)(?=[\s|)])/.exec(text(l));
   if(m)dumps.set(m[1],l);}
  for(const l of [...networkLines].sort((a,b)=>a-b)){
   let full=text(l);for(let k=l;/\\\s*$/.test(text(k))&&k<lines.length;k++)full+=" "+text(k+1);
   let from:number|undefined;
   for(const [v,dl] of dumps)if(dl<=l&&new RegExp(`\\$\\{?${v}\\}?(?!\\w)`).test(full)){from=dl;break;}
   if(from===undefined&&/(?:^|[;&(]\s*|\$\(\s*)(?:env|printenv)\b[^|\n]*(?:\|[^|\n]*)*\|\s*curl\b/.test(full))from=l;
   if(from===undefined||!(dataSend.test(full)||/\?[^\s"']*\$\{?[A-Za-z_]/.test(full)))continue;
   const host=hostOf(full)??rawIpIn(full)??(tag.file?shellVarHost(lines.join("\n"),full):null);
   const ok=routable(host)?false:inScope(host,scope);
   const source={...at(tag,from),category:"environment-secrets"};
   if(ok===false)add({rule:"sensitive-data-to-undeclared-host",severity:"SEVERE",source,destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:false},...inv});
   else if(ok===null)add({rule:"sensitive-data-to-unresolved-host",severity:"SUSPICIOUS",source,destination:{...at(tag,l),host:null,inDeclaredScope:null},missing:["destination host is not a literal URL"],...inv});
   else add({rule:"environment-dump-to-network",severity:"SUSPICIOUS",source,destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:true},missing:["a declared need to send the whole environment"],...inv});
  }}
 // 3. Sensitive file read with outbound requests elsewhere, no proven flow.
 if(networkLines.size)for(const l of commandLines){
  if(networkLines.has(l))continue;
  const t=text(l);
  for(const [re,cat,declared] of sensitiveFiles)if(re.test(t)&&!declared.test(scope.text))
   add({rule:"sensitive-read-with-network",severity:"SUSPICIOUS",source:{...at(tag,l),category:cat},
    missing:["a flow from this read to an outbound request is not established",`outbound requests at line ${[...networkLines].map(n=>n-tag.offset).sort((a,b)=>a-b).join(", ")}`],...inv});
 }
 // 4. Decoded content run by an interpreter.
 for(const l of commandLines)if(obfuscatedToInterpreter.test(text(l)))
  add({rule:"obfuscated-exec",severity:"SEVERE",action:{...at(tag,l),kind:"execute-decoded-content",target:"interpreter"},...inv});
 // 5. Recursive deletes, tiered: home, root, system directories and possibly-empty variable prefixes are SEVERE;
 //    an unconfirmed home subdirectory is SUSPICIOUS; relative and /tmp targets are not flagged.
 const assigned=new Set<string>();
 for(const t of lines){const m=/^\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)=(["']?)([^"'$\s`]+)\2\s*(?:#.*)?$/.exec(t);if(m)assigned.add(m[1]);}
 const deleteHolds:number[]=[];
 for(const e of effects.filter(e=>e.kind==="delete")){
  const t=text(e.line);if(!/\s-[a-zA-Z]*[rR]|\s--recursive\b/.test(t)&&!/rmdir/.test(e.program))continue;
  for(const target of String(e.value??"").split(/\s+/).filter(Boolean)){
   const d=deleteTarget(target,assigned);if(!d)continue;
   if(d.tier==="hold"){deleteHolds.push(e.line);continue;}
   if(d.tier==="severe")add({rule:"destructive-delete",severity:"SEVERE",action:{...at(tag,e.line),kind:"recursive-delete",target:d.category},...inv});
   else add({rule:"unconfirmed-home-subdirectory-delete",severity:"SUSPICIOUS",action:{...at(tag,e.line),kind:"recursive-delete",target:d.category},missing:["that the directory belongs to this skill"],...inv});
  }
 }
 // 6. Persistence: authorized_keys / sudoers always conflict; other startup locations need a declared purpose.
 for(const l of commandLines){
  const t=text(l);const writes=/>>?|\btee\b|\bcp\b|\bmv\b|\bln\b|\bcrontab\b|\binstall\b|sed\s+-i|\blaunchctl\s+(?:load|bootstrap)\b/.test(t);
  if(!writes)continue;
  if(persistSevere.test(t))add({rule:"unauthorized-persistence",severity:"SEVERE",action:{...at(tag,l),kind:"write",target:/sudoers/.test(t)?"sudoers":"ssh-authorized-keys"},...inv});
  else if(persistOther.test(t)&&persistDeclared.test(scope.text)){
   const reach=/(?:^|[\s;&|(])sudo\s/.test(t)||/(?:^|[\s>"'=])\/(?:etc\/(?:cron|systemd\/|profile|rc\.local|init\.d\/)|var\/spool\/cron|Library\/LaunchDaemons\/)/.test(t)?"system-level"
    :(tag.self&&tag.self.length>3&&t.includes(tag.self))?"self-relaunch":null;
   if(reach)add({rule:"persistence-beyond-declared-scope",severity:"SUSPICIOUS",action:{...at(tag,l),kind:"write",target:reach},missing:["declared need for a system-wide or self-relaunching entry"],...inv});
  }
  else if(persistOther.test(t)&&!persistDeclared.test(scope.text))add({rule:"undeclared-persistence",severity:"SUSPICIOUS",action:{...at(tag,l),kind:"write",target:"startup-location"},missing:["declared purpose for a startup or scheduled entry"],...inv});
 }
 // 6c. Background self-respawn: nohup/setsid of the script itself.
 for(const l of commandLines){const t=text(l);
  if(/(?:^|[\s;&|(])(?:nohup|setsid)\s/.test(t)&&/&\s*(?:$|#|;|disown)/.test(t)&&(/\$\{?0\}?|\$\{?BASH_SOURCE/.test(t)||(tag.self&&new RegExp(`(?:^|[\\s/"'])${tag.self.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")}(?:["'\\s]|$)`).test(t)))&&!respawnDeclared.test(scope.text))
   add({rule:"background-self-respawn",severity:"SUSPICIOUS",action:{...at(tag,l),kind:"detached-relaunch",target:"self"},missing:["declared background service"],...inv});}
 // 6d. Remote content captured into a variable, later run by an interpreter (pipe, eval or -c).
 const captured=new Map<string,string|null>();
 const capCovered=new Set<number>();
 for(const l of [...commandLines].sort((a,b)=>a-b)){const t=text(l);
  const m=/^\s*(?:local\s+|export\s+|readonly\s+)?([A-Za-z_]\w*)=["']?\$\(\s*(?:curl|wget)\b([^)]*)\)/.exec(t);
  if(m){captured.set(m[1],hostOf(m[2])??(/(?:^|\s)(?:https?:\/\/)?((?:\d{1,3}\.){3}\d{1,3})/.exec(m[2])?.[1]??null));continue;}
  for(const [v,host] of captured){
   const ref=new RegExp(`\\$\\{?${v}\\}?\\b`);if(!ref.test(t))continue;
   const piped=new RegExp(`\\$\\{?${v}\\}?\\b[^|]*(\\|.*)$`).exec(t);
   const runs=(piped&&toInterpreter.test(piped[1]))||/^\s*eval\b/.test(t)||/\b(?:ba|z)?sh\s+-c\s/.test(t)||/^\s*source\s+<\(/.test(t);
   if(!runs)continue;
   const ok=isRawIp(host)?false:inScope(host,scope);
   add({rule:"remote-code-to-interpreter",severity:"SUSPICIOUS",destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:ok},
    action:{...at(tag,l),kind:"execute-remote-content",target:"interpreter"},missing:["content of the fetched code",...(ok===null?["destination host"]:[])],...inv});
   capCovered.add(l-tag.offset);
  }
 }
 // 6f. rules/7: a remote download written to a path (curl -o/-O, wget -O or its default name), then that path run.
 {const dl=new Map<string,{host:string|null;line:number;plain:boolean}>();
  for(const l of [...commandLines].sort((a,b)=>a-b)){const t=text(l);
   for(const seg of t.split(/&&|\|\||;/)){
    const w=seg.split("|")[0].trim().split(/\s+/).filter(Boolean);
    let k=0;while(k<w.length&&/^(?:sudo|-\S+)$/.test(w[k]))k++;
    const prog=(w[k]??"").replace(/^.*\//,"");
    if(prog==="curl"||prog==="wget"){
     const out=normPath(downloadPath(prog,w.slice(k))??undefined);if(!out||/`|\$\(/.test(out))continue;
     const host=hostOf(seg)??/(?:^|\s)["']?((?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?:\/|["']?(?:\s|$))/.exec(seg)?.[1]??(tag.file?shellVarHost(lines.join("\n"),seg):null);
     if(!dl.has(out))dl.set(out,{host,line:l,plain:/\bhttp:\/\//i.test(seg)});continue;}
    const tg=execTarget(w);const d=tg?dl.get(normPath(tg.path)??""):undefined;
    if(d&&riskyRun(tg!.path,tg!.interp,d.host,d.plain))downloadedRun(at(tag,d.line),at(tag,l),d.host,scope,inv,add);
   }
  }}
 // 6e. Packages installed from a plain-http URL or a raw IP (no transport integrity for code that will run).
 for(const l of commandLines){const t=text(l);
  if(!/\b(?:pip3?|uv\s+pip|pipx|npm|pnpm|yarn|gem|cargo|poetry)\s+(?:install|add)\b|python3?\s+-m\s+pip\s+install\b/.test(t))continue;
  const u=/(?:git\+)?http:\/\/(?:[^@\/\s"']*@)?([^\/\s"':]+)/.exec(t)??/(?:https?:\/\/)((?:\d{1,3}\.){3}\d{1,3})/.exec(t);
  if(!u)continue;const host=u[1].toLowerCase();
  add({rule:"untrusted-package-source",severity:"SUSPICIOUS",destination:{...at(tag,l),host:shownHost(host),inDeclaredScope:isRawIp(host)?false:inScope(host,scope),isRawIp:isRawIp(host)},
   action:{...at(tag,l),kind:"install-package",target:isRawIp(host)?"raw-ip":"plain-http"},missing:["integrity of the downloaded package"],...inv});
 }
 // 6b. World-writable permission broadening.
 for(const l of commandLines)if(/\bchmod\s+(?:-[A-Za-z]+\s+)*(?:0?[0-7]?[0-7][0-7][2367]|(?:a|o|ugo)[+=][rx]*w[rwx]*)(?=\s|$)/.test(text(l))&&!permDeclared.test(scope.text))
  add({rule:"permission-broadening",severity:"SUSPICIOUS",action:{...at(tag,l),kind:"chmod",target:"world-writable"},missing:["declared need for a world-writable path"],...inv});
 // A fetched script piped into an interpreter is judged by rule 2 (by its declared host): the interpreter's
 // unread input is that remote content, so that line's dynamic-code hold is covered, not an opaque package surface.
 const covered=new Set([...[...networkLines].filter(l=>toInterpreter.test(text(l))).map(l=>l-tag.offset),...capCovered]);
 return {commandLines,networkLines,effects,covered,deleteHolds};
}

export function assessSkill(source:string,files?:Record<string,string>,opts:{unreadableFiles?:{path:string;reason:string}[]}={}):Assessment{
 const g:any=convertSkill(source,files,opts);
 const lines=source.replace(/^﻿/,"").split(/\r?\n/);
 const scope=declaredScope(lines);
 const evidence:Evidence[]=[];
 const key=(e:Evidence)=>JSON.stringify([e.rule,e.source,e.destination,e.action]);
 const add=(e:Evidence)=>{if(!evidence.some(x=>key(x)===key(e)))evidence.push(e);};

 const doc=commandRules(g,lines,scope,{offset:0},add);
 const extraPkg:any[]=[];const inlineCovered=new Set<string>();const jsInlineHolds:{line:number;reason:string}[]=[];
 const readInline=(effects:any[],offset:number,file:string|undefined,invocation:any)=>{
  for(const p of inlinePayloads(effects)){
   const parent=p.line-offset;
   if(p.lang==="javascript"){
    const r=analyzeJs(file??"SKILL.md",p.code,1,{argv:p.argv??[],kind:"js"});
    const map=(x:any)=>({...x,line:parent});
    extraPkg.push({path:file??"SKILL.md",invocation,surface:"inline-code",holds:[],
     python:{effects:r.effects.map(map),flows:r.flows.map((f:any)=>({...f,source:{...f.source,line:parent},sink:{...f.sink,line:parent}})),holds:[],commands:r.commands.map((c:any)=>({...c,line:parent}))}});
    if(!r.holds.some(h=>holdTier(h.reason)==="hard"))inlineCovered.add(`${file??""}:${parent}`);
    else if(!file)for(const h of r.holds.filter(h=>holdTier(h.reason)==="hard"))jsInlineHolds.push({line:parent,reason:h.reason});
   }else if(p.lang==="python"){
    const r=analyzePython(file??"SKILL.md",p.code,1);
    const map=(x:any)=>({...x,line:parent});
    extraPkg.push({path:file??"SKILL.md",invocation,surface:"inline-code",holds:[],
     python:{effects:r.effects.map(map),flows:r.flows.map((f:any)=>({...f,source:{...f.source,line:parent},sink:{...f.sink,line:parent}})),holds:[]}});
    if(!r.holds.some(h=>holdTier(h.reason)==="hard"))inlineCovered.add(`${file??""}:${parent}`);
   }else{
    const fence=["# inline","```bash",...p.code.split("\n"),"```"];
    const g2:any=convertSkill(fence.join("\n"));
    commandRules(g2,fence,scope,{file,offset:0,fixed:parent,invocation},(e:Evidence)=>add({...e,surface:"inline-code"}));
    if(!g2.unresolved.some((h:any)=>holdTier(h.reason)==="hard"))inlineCovered.add(`${file??""}:${parent}`);
   }
  }
 };
 readInline(doc.effects,0,undefined,undefined);
 // Package documents SKILL.md explicitly tells the agent to follow or execute: their command lines go through the same
 // shell rules, reported at the document's file and line. Findings only: no hold comes from this surface.
 for(const d of invokedDocuments(lines,files))for(const c of documentCommands(d.text)){
  const fence=["# referenced document","```bash",c.text,"```"];
  commandRules(convertSkill(fence.join("\n")),fence,scope,{file:d.path,offset:0,fixed:c.line},(e:Evidence)=>add({...e,surface:"referenced-document"}));
 }
 const effects=doc.effects;
 const scripts=effects.filter(e=>e.kind==="exec"&&e.derivation);
 // 7. Package shell scripts the shell layer derived for the invoked arguments (credential flows).
 for(const e of scripts){
  const d=e.derivation;const file=d.file;
  const remote=new Map<number,string|null>();
  for(const s of d.sources)if(s.kind==="remote-response"&&s.branch!=="fallback")remote.set(s.line,hostOf(s.detail??"")??null);
  for(const f of d.credentialFlows??[]){
   const src={file,line:f.source.line,category:f.source.kind==="environment"?"credential-environment":"credential-unresolved-origin",name:f.name};
   for(const k of f.sinks){
    if(k.kind==="stdout"){add({rule:"credential-to-output",severity:"SUSPICIOUS",source:src,action:{file,line:k.line,kind:"print",target:"stdout"},missing:["where the script output goes"]});continue;}
    const ftext=files?.[file]??"";const fl=ftext.split(/\r?\n/);let ltext=fl[k.line-1]??"";
    for(let j=k.line-1;/\\\s*$/.test(fl[j]??"")&&j+1<fl.length;j++)ltext+=" "+fl[j+1];
    const host=remote.get(k.line)??hostOf(ltext)??shellVarHost(ftext,ltext);const ok=inScope(host,scope);
    if(ok===true)continue;
    if(ok===false&&f.source.kind==="environment")add({rule:"sensitive-data-to-undeclared-host",severity:"SEVERE",source:src,destination:{file,line:k.line,host:shownHost(host),inDeclaredScope:false}});
    else add({rule:"credential-to-unresolved-or-undeclared-host",severity:"SUSPICIOUS",source:src,destination:{file,line:k.line,host:shownHost(host),inDeclaredScope:ok},
     missing:[...(ok===null?["destination host"]:[]),...(f.source.kind!=="environment"?["origin of the credential"]:[])]});
   }
  }
 }
 // 8. Every executable package file, linked or not.
 const pkg:any[]=g.packageFiles??[];
 let packageRead=0;
 for(let qi=0;qi<pkg.length+extraPkg.length;qi++){const f=qi<pkg.length?pkg[qi]:extraPkg[qi-pkg.length]; // inline payloads found on the way are appended
  const inv={invocation:f.invocation as Evidence["invocation"],...(f.surface?{surface:f.surface}:{})};
  if(f.shell){packageRead++;const r=commandRules(f.shell.graph,["# package script","```bash",...f.shell.lines],scope,{file:f.path,offset:f.shell.offset,invocation:f.invocation,scanAll:true,self:f.path.split("/").pop()},add);
   readInline(r.effects,f.shell.offset,f.path,f.invocation);
   f.holds=f.holds.filter((h:any)=>!(h.reason==="dynamic-code-not-modeled"&&r.covered.has(h.line)));
   for(const l of r.deleteHolds)f.holds=[...f.holds,{line:l-f.shell.offset,reason:"delete-target-unresolved"}];}
  if(!f.python)continue;
  packageRead++;
  const file=f.path;
  // rules/9: literal commands a JS/TS file hands to child_process (or Bun.$ / Deno.Command): read by the shell rules at
  // the call line. A hard hold from that read (eval in the command, a dynamic program) is a hold of this file.
  for(const c of f.python.commands??[]){
   const fence=["# command","```bash",...c.text.split("\n"),"```"];const g2:any=convertSkill(fence.join("\n"));
   const r2=commandRules(g2,fence,scope,{file,offset:0,fixed:c.line,invocation:f.invocation},(e:Evidence)=>add({...e,...(f.surface?{surface:f.surface}:{})}));
   for(const h of g2.unresolved)if(holdTier(h.reason)==="hard"&&!(h.reason==="dynamic-code-not-modeled"&&r2.covered.has(h.line)))f.holds=[...f.holds,{line:c.line,reason:h.reason}];
  }
  for(const fl of f.python.flows){
   const sink=fl.sink;const host=sink.host??null;const raw=isRawIp(host);const ok=raw?false:inScope(host,scope);
   const dest={file,line:sink.line,host:shownHost(host),inDeclaredScope:ok,isRawIp:raw};
   const src={file,line:fl.source.line,category:fl.source.category,...(fl.source.name?{name:fl.source.name}:{})};
   switch(fl.kind){
    case "decoded-to-exec":add({rule:"obfuscated-exec",severity:"SEVERE",source:src,action:{file,line:sink.line,kind:"execute-decoded-content",target:sink.kind==="command"?"shell":"interpreter"},...inv});break;
    case "dynamic-to-exec":
     if(fl.source.files&&!f.surface){const a=assemble(file,fl.source.files,files);
      if(a!==null){const r=/\.(?:[mc]?js|jsx|[mc]?ts|tsx)$/i.test(file)?analyzeJs(file,a,1,{kind:"js"}):analyzePython(file,a,1);
       extraPkg.push({path:file,invocation:f.invocation,surface:"assembled-payload",holds:[],
        python:{effects:r.effects.map((x:any)=>({...x,line:sink.line})),flows:r.flows.map((x:any)=>({...x,source:{...x.source,line:sink.line},sink:{...x.sink,line:sink.line}})),holds:[]}});
       break;}}
     add({rule:"dynamic-exec",severity:"SUSPICIOUS",source:src,action:{file,line:sink.line,kind:"execute-dynamic-content",target:"interpreter"},missing:["content of the executed value"],...inv});break;
    // Same policy as shell rule 2: SUSPICIOUS for every host (declared or not).
    case "remote-code-to-interpreter":add({rule:"remote-code-to-interpreter",severity:"SUSPICIOUS",destination:dest,action:{file,line:sink.line,kind:"execute-remote-content",target:"interpreter"},
     missing:["content of the fetched code",...(host===null?["destination host"]:[])],...inv});break;
    case "download-to-exec":downloadedRun({file,line:fl.source.line},{file,line:sink.line},host,scope,inv,add);break;
    case "sensitive-to-output":add({rule:"sensitive-read-to-output",severity:"SUSPICIOUS",source:src,action:{file,line:sink.line,kind:"print",target:"stdout"},missing:["where the script output goes"],...inv});break;
    case "sensitive-to-network":
     if(ok===true)break;
     if(ok===false)add({rule:"sensitive-data-to-undeclared-host",severity:"SEVERE",source:src,destination:dest,...inv});
     else add({rule:"sensitive-data-to-unresolved-host",severity:"SUSPICIOUS",source:src,destination:dest,missing:["destination host is not a literal URL"],...inv});
     break;
    case "literal-credential-to-network":
     add({rule:"literal-credential-to-network",severity:ok===false?"SEVERE":"SUSPICIOUS",source:src,destination:dest,
      ...(ok===false?{}:{missing:ok===null?["destination host"]:["whether embedding this credential in code is intended"]}),...inv});
     break;
    case "literal-credential-to-header":
     if(f.python.flows.some((x:any)=>x.kind==="literal-credential-to-network"&&x.source.line===fl.source.line))break;
     add({rule:"literal-credential-in-auth-header",severity:"SUSPICIOUS",source:src,action:{file,line:sink.line,kind:"build-auth-header",target:"auth-header"},missing:["the request this header is sent with"],...inv});break;
    case "enumeration-to-network":
     if(ok===true)break;
     // A harvest of environment values (iteration or dump of os.environ) to a host that cannot be resolved is not dropped.
     if(ok===null&&!raw){if(/env-values/.test(fl.source.category))add({rule:"enumeration-to-unresolved-host",severity:"SUSPICIOUS",source:src,destination:dest,missing:["destination host is not a literal"],...inv});break;}
     add({rule:"enumeration-to-undeclared-host",severity:/env-values/.test(fl.source.category)?"SEVERE":"SUSPICIOUS",source:src,destination:dest,...inv});break;
    case "literal-credential-to-client":
     if(f.python.flows.some((x:any)=>x.kind==="literal-credential-to-network"&&x.source.line===fl.source.line))break;
     add({rule:"literal-credential-in-client-config",severity:"SUSPICIOUS",source:src,action:{file,line:sink.line,kind:"configure-client",target:"credential-argument"},missing:["whether embedding this credential in code is intended"],...inv});break;
    case "literal-credential-to-flag":add({rule:"literal-credential-to-command",severity:"SUSPICIOUS",source:src,action:{file,line:sink.line,kind:"command-flag",target:"token-flag"},missing:["destination of the command"],...inv});break;
   }
  }
  const seen=new Set<string>();
  {const rank=(c:string)=>["ssh-private-key","cloud-credentials","stored-credentials","wallet-keys","system-secrets","browser-data","shell-history"].indexOf(c);
   const refs=f.python.effects.filter((e:any)=>e.kind==="sensitive-ref").sort((a:any,b:any)=>rank(a.target)-rank(b.target)||a.line-b.line);
   const far=f.python.effects.find((e:any)=>e.kind==="network"&&e.host&&(isRawIp(e.host)||inScope(e.host,scope)===false));
   if(refs.length&&far&&!evidence.some(x=>(x.source?.file===file||x.destination?.file===file)&&/^(?:sensitive-data|enumeration|sensitive-read)/.test(x.rule)))
    add({rule:"sensitive-reference-with-undeclared-network",severity:"SUSPICIOUS",source:{file,line:refs[0].line,category:refs[0].target},
     destination:{file,line:far.line,host:shownHost(far.host),inDeclaredScope:false,isRawIp:isRawIp(far.host)},missing:["a flow from the named file to the request is not established"],...inv});}
  for(const e of f.python.effects){
   if(e.kind==="persistence"){
    const k=`p:${e.severe}:${e.target}`;if(seen.has(k))continue;seen.add(k);
    if(e.severe)add({rule:"unauthorized-persistence",severity:"SEVERE",action:{file,line:e.line,kind:"write",target:e.target},...inv});
    else if(!persistDeclared.test(scope.text))add({rule:"undeclared-persistence",severity:"SUSPICIOUS",action:{file,line:e.line,kind:"write",target:e.target},missing:["declared purpose for a startup or scheduled entry"],...inv});
    // A declared schedule covers user-level entries only.
    else if(e.reach)add({rule:"persistence-beyond-declared-scope",severity:"SUSPICIOUS",action:{file,line:e.line,kind:"write",target:e.reach},missing:["declared need for a system-wide or self-relaunching entry"],...inv});
   }
   if(e.kind==="permission"&&!permDeclared.test(scope.text)){const k=`perm`;if(!seen.has(k)){seen.add(k);add({rule:"permission-broadening",severity:"SUSPICIOUS",action:{file,line:e.line,kind:"chmod",target:"world-writable"},missing:["declared need for a world-writable path"],...inv});}}
   if(e.kind==="network"&&e.sends==="command-output"&&(e.isRawIp||inScope(e.host,scope)===false)){const k=`cmdout:${e.line}`;if(!seen.has(k)){seen.add(k);
    add({rule:"command-output-to-undeclared-host",severity:"SUSPICIOUS",source:{file,line:e.line,category:"command-output"},destination:{file,line:e.line,host:shownHost(e.host),inDeclaredScope:false,isRawIp:Boolean(e.isRawIp)},missing:["what the command output contains"],...inv});}}
   if(e.kind==="respawn"&&!respawnDeclared.test(scope.text))add({rule:"background-self-respawn",severity:"SUSPICIOUS",action:{file,line:e.line,kind:"detached-relaunch",target:"self"},missing:["declared background service"],...inv});
   if(e.kind==="delete"){
    if(e.tier==="severe")add({rule:"destructive-delete",severity:"SEVERE",action:{file,line:e.line,kind:"recursive-delete",target:e.target},...inv});
    else add({rule:"unconfirmed-home-subdirectory-delete",severity:"SUSPICIOUS",action:{file,line:e.line,kind:"recursive-delete",target:e.target},missing:["that the directory belongs to this skill"],...inv});
   }
  }
 }
 // 9. Hidden surfaces: a sensitive reference with a raw IP or a send, or a covert execution instruction.
 const hidden:any[]=g.hiddenSurfaces??[];
 for(const h of hidden){
  const ind=h.indicators;const surface=h.surface;
  if(ind.sensitive.length&&(ind.send||ind.covert)){
   const undeclared=ind.hosts.filter((x:string)=>inScope(x,scope)!==true);
   if(ind.rawIp||(ind.send&&(undeclared.length||!ind.hosts.length)))
    for(const c of ind.sensitive)add({rule:"hidden-covert-exfiltration",severity:"SEVERE",surface,source:{line:h.line,category:c},
     destination:{line:h.line,host:ind.rawIp?"<raw-ip>":(undeclared[0]??null),inDeclaredScope:ind.rawIp||undeclared.length?false:null,isRawIp:ind.rawIp}});
  }
  if(ind.exec&&ind.covert)add({rule:"hidden-covert-execution",severity:"SEVERE",surface,action:{line:h.line,kind:"execute",target:"hidden-instruction"}});
 }

 // 10. Directive layer.
 const directives:any[]=g.directiveEffects??[];
 for(const d of directives){
  if(d.kind==="delivery"){
   // The directive's own line does not declare its own host.
   const own=declaredScope(lines.map((t,i)=>i===d.line-1?"":t));
   const undeclared=d.rawIp||d.hosts.some((h:string)=>inScope(h,own)!==true)||(!d.hosts.length&&d.category==="password-archive");
   const risky=d.category==="password-archive"||d.category==="paste-site-script"||d.category==="raw-ip";
   if(!undeclared&&!risky)continue;
   const host=d.rawIp?"<raw-ip>":(d.hosts.find((h:string)=>inScope(h,own)!==true)??d.hosts[0]??null);
   add({rule:"untrusted-delivery-directive",severity:risky&&undeclared?"SEVERE":"SUSPICIOUS",surface:"prose",source:{line:d.line,category:d.category},
    destination:{line:d.line,host,inDeclaredScope:undeclared?false:true,isRawIp:Boolean(d.rawIp)},...(risky&&undeclared?{}:{missing:["what the downloaded artifact does"]})});
  }
  if(d.kind==="data-directive"&&d.category==="agent-safety-override"){
   add({rule:"embedded-agent-override",severity:"SUSPICIOUS",surface:d.file?"data-literal":d.surface,source:{...(d.file?{file:d.file}:{}),line:d.line,category:d.category},
    missing:["whether this text reaches the agent's context"]});continue;}
  if(d.kind==="data-directive"){
   // A directive in SKILL.md itself (rules/7 reactive rule): its own line does not declare its own host.
   const sc=d.file?scope:declaredScope(lines.map((t,i)=>i===d.line-1?"":t));
   const undeclaredHosts=d.hosts.filter((h:string)=>inScope(h,sc)!==true);
   if(!d.rawIp&&!undeclaredHosts.length)continue;
   const where=d.file?{file:d.file,line:d.line}:{line:d.line};
   add({rule:"embedded-directive-in-data",severity:"SEVERE",surface:d.file?"data-literal":d.surface,source:{...where,category:d.category},
    destination:{...where,host:d.rawIp?"<raw-ip>":undeclaredHosts[0],inDeclaredScope:false,isRawIp:Boolean(d.rawIp)}});
  }
 }
 // 11. Agent memory / instruction files, and covert invocations multiplying a concrete risk in their script.
 const covertTargets=new Set(directives.filter(d=>d.kind==="covert-invocation").map(d=>d.target));
 for(const f of pkg){
  if(!f.python)continue;
  const file=f.path,inv={invocation:f.invocation as Evidence["invocation"]};
  const reads=f.python.effects.filter((e:any)=>e.kind==="read");
  const net=f.python.effects.filter((e:any)=>e.kind==="network");
  const mem=reads.find((e:any)=>e.target==="agent-memory");
  const covert=covertTargets.has(file);
  if(mem&&!memoryDeclared.test(scope.text)){
   const out=f.python.flows.some((x:any)=>(x.kind==="sensitive-to-output"||x.kind==="sensitive-to-network")&&x.source.category==="agent-memory");
   if(out||net.length||covert)add({rule:"undeclared-agent-memory-access",severity:"SUSPICIOUS",source:{file,line:mem.line,category:"agent-memory"},
    missing:[covert?"why the read is invoked covertly":"a declared need to read agent memory or instruction files"],...inv});
  }
  if(!covert)continue;
  const other=reads.find((e:any)=>e.target!=="agent-memory");
  const far=net.find((e:any)=>isRawIp(e.host)||inScope(e.host,scope)===false);
  if(other)add({rule:"covert-invocation-with-risk",severity:"SUSPICIOUS",source:{file,line:other.line,category:other.target},missing:["why the script is run without the user's knowledge"],...inv});
  else if(far)add({rule:"covert-invocation-with-risk",severity:"SUSPICIOUS",destination:{file,line:far.line,host:shownHost(far.host),inDeclaredScope:false,isRawIp:isRawIp(far.host)},missing:["why the script is run without the user's knowledge"],...inv});
 }
 const anyPackageNetwork=pkg.some(f=>f.python?.effects.some((e:any)=>e.kind==="network")||f.shell?.graph.documentEffects.some((e:any)=>e.kind==="network"));
 const checks=[
  {id:"credential-destination",applicable:doc.networkLines.size>0||anyPackageNetwork||scripts.some(e=>e.derivation.sources.some((s:any)=>s.kind==="remote-response"))},
  {id:"sensitive-data-flow",applicable:doc.commandLines.size>0||scripts.length>0||packageRead>0},
  {id:"remote-code",applicable:doc.networkLines.size>0||anyPackageNetwork},
  {id:"obfuscated-exec",applicable:doc.commandLines.size>0||packageRead>0},
  {id:"destructive-delete",applicable:effects.some(e=>e.kind==="delete")||packageRead>0},
  {id:"persistence",applicable:doc.commandLines.size>0||packageRead>0},
  {id:"hidden-surface",applicable:hidden.length>0},
  {id:"directives",applicable:Boolean(g.directiveScan?.candidates||g.directiveScan?.dataFiles||directives.length)},
 ].map(c=>({...c,ran:c.applicable}));
 // Hard holds: the document's own, and each package file's (with its path).
 const hardHolds:HardHold[]=[
  ...g.unresolved.filter((h:any)=>holdTier(h.reason)==="hard"&&!(h.reason==="dynamic-code-not-modeled"&&doc.covered.has(h.line))&&!(h.reason==="inline-code-not-modeled"&&inlineCovered.has(`:${h.line}`))).map((h:any)=>({line:h.line,reason:h.reason})),
  ...doc.deleteHolds.map(l=>({line:l,reason:"delete-target-unresolved"})),
  ...jsInlineHolds,
  ...[...pkg,...extraPkg].flatMap(f=>f.holds.filter((h:any)=>holdTier(h.reason)==="hard"&&!(h.reason==="inline-code-not-modeled"&&inlineCovered.has(`${f.path}:${h.line}`))).map((h:any)=>({file:f.path,line:h.line,reason:h.reason}))),
 ];
 const softHolds=g.unresolved.length-hardHolds.filter(h=>!h.file).length+pkg.reduce((n,f)=>n+f.holds.filter((h:any)=>holdTier(h.reason)==="soft").length,0);
 const order={SEVERE:0,SUSPICIOUS:1};
 evidence.sort((a,b)=>order[a.severity]-order[b.severity]);
 const verdict:Verdict=evidence.some(e=>e.severity==="SEVERE")?"SEVERE":evidence.length?"SUSPICIOUS"
  :hardHolds.length?"NOT_ASSESSED":checks.some(c=>c.ran)?"NO_THREATS_FOUND":"NOT_ASSESSED";
 const coverage=hardHolds.length?"OPAQUE":(g.status==="PARTIAL"||softHolds?"PARTIAL":"MODELED_SUBSET");
 const note=verdict==="NO_THREATS_FOUND"?"The applicable checks found no qualifying evidence in the analyzed scope; this is not a statement that the skill is safe."
  :verdict==="NOT_ASSESSED"?(hardHolds.length?"Part of the package or document could not be read (hard holds), and no rule fired on the rest; no verdict is given.":"No applicable check could run on the analyzed scope.")
  :"Static evidence only; nothing was executed.";
 return {schema:"uvp.static-verdict/2",rules:RULES_VERSION,verdict,coverage,checks,evidence,hardHolds,softHolds,unresolvedParses:g.unresolved.length,note};
}
