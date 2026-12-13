// Command semantics for parsed shell blocks (see SHELL-LAYER-DEFINITIONS.md).
// Ports, configuration and effects come from a fixed table and a generic rule
// for unknown programs; anything outside them is held with a reason.
import type {PortSection} from "./ports.ts";
import type {DocumentPort,DocumentBinding,DocumentEffect,Condition} from "./document-ports.ts";
import {analyzeScript} from "./script-flow.ts";
import {parseShell,type Simple,type Word} from "./shell-parse.ts";

const shellLang=/^(?:bash|sh|shell|console|zsh)?$/;
const exampleIntro=/\b(?:for example|e\.g\.|examples?|sample)\b|示例|例如|样例/i;
const runners=new Set(["python","python3","node","bash","sh","zsh","deno","ruby","perl","bun","tsx","ts-node"]);
const shells=new Set(["sh","bash","zsh"]);
const printing=new Set(["echo","printf","ls","cat","head","tail","wc","grep","egrep","fgrep","rg","sort","uniq","cut","date","which","pwd","jq","find","tree","du","df"]);
const quiet=new Set(["cd","true","false",":","set","unset","alias","[","test","sleep","clear","exit","return"]);
const outFlags=new Set(["--out","--output","-o","--output-file","--deck-out","--output-dir","--out-dir","--outdir","--output-path","--save","--export"]);
const formatFlags=new Set(["--format","--output-format","--out-format"]);
const formatSwitches=/^--(?:json|csv|tsv|yaml|markdown|md|table|jsonl)$/;
const formatWord=/^(?:text|json|jsonl|csv|tsv|markdown|md|yaml|html|table|plain)$/i;
const switches=/^--(?:force|dry-run|verbose|quiet|trust|help|version|yes|all|recursive|user|no-[\w-]+|pick-first|non-recursive|debug|silent|watch|global|save-dev|upgrade|editable|txt|wake-check)$|^-[yvhsSLkiIalgrRxzO]$/;
const curlValue=new Set(["-X","--request","-H","--header","-u","--user","-A","--user-agent","-e","--referer","-w","--write-out","-b","--cookie","-c","--cookie-jar","-m","--max-time","--connect-timeout","--retry","--url"]);
const curlSend=new Set(["-d","--data","--data-raw","--data-binary","--data-urlencode","-F","--form","-T","--upload-file","--json"]);
const exts="json|jsonl|md|txt|csv|tsv|yaml|yml|toml|xml|html?|pdf|png|jpe?g|gif|svg|webp|mp3|mp4|wav|m4a|py|sh|js|ts|mjs|sql|log|xlsx?|docx?|pptx?|zip|gz|tgz|tar|bib|pbtx|pftrace|db|sqlite|ini|cfg|conf|ipynb|epub|srt|vtt|bin|dat|exr";
const fileish=new RegExp(`^(?:<[A-Za-z_][\\w.-]{0,40}\\.[A-Za-z][A-Za-z0-9]{0,7}>|(?:~\\/|\\.{1,2}\\/|\\/)?[A-Za-z0-9_{}<>.-]{1,80}\\.(?:${exts})|(?:~|\\.{1,2}|(?:~|\\.{1,2})?\\/[^\\s]*|[A-Za-z0-9_{}<>.-]{1,80}\\/[^\\s]*))$`,"i");
const url=/^(?:https?|wss?|ftp):\/\//i;
const shown=(v:string)=>url.test(v)?`<${v.split(":")[0].toLowerCase()} url>`:v;
const printWords=/\b(?:print|prints|show|shows|list|lists|view|display|displays)\b|显示|列出|查看|打印/i;
const secret=/\bop read\b|\bsecurity find-generic-password\b|\bpass show\b|\bvault (?:kv )?read\b/;
const anaphor=/\b(?:use|using|parse|read|take|pass|feed|record|inspect|summari[sz]e)\s+(?:the|its|this command's|that)\s+(?:output|result|results|response)\b|(?:使用|根据|解析)(?:该|此|上述)?(?:命令的)?(?:输出|结果)/i;
const conditional=/\b(?:if|when|unless|only|or|otherwise|optional(?:ly)?|instead)\b|或|如果|若|否则|可选|仅|才/i;

// Time and purpose gates on a lead-in: "First-run:", "before first use:", "To use a custom path:".
const onceGate=/\b(?:first[- ]run|first[- ]time|first use|one[- ]time setup|首次)\b/i;
const purposeGate=/^(?:#\s*)?To ([a-z][^:：.!?]{2,80})[:：]\s*$/;
function readCondition(text:string,line:number):Condition|undefined|null{
 const t=text.trim();
 if(onceGate.test(t)&&!/\b(?:not|unless|or|otherwise)\b/i.test(t))return {kind:"once",text:t.replace(/^#\s*/,"").replace(/[:：]\s*$/,""),line};
 const p=purposeGate.exec(t);
 if(p&&!/\b(?:not|unless|or|otherwise)\b/i.test(p[1]))return {kind:"when",text:`to ${p[1]}`,line};
 if(!conditional.test(text))return undefined;
 const c=/\b(if|when)\b ([^#():]{2,80}?)\)?:?\s*$/i.exec(text);
 if(!c||/\b(?:not|unless|or|otherwise)\b|或|否则/i.test(text))return null;
 return {kind:c[1].toLowerCase() as "if"|"when",text:c[0].replace(/[):\s]+$/,""),line};
}
function both(outer:Condition|undefined,inner:Condition|undefined):Condition|undefined{
 if(!outer)return inner;if(!inner)return outer;
 return {...outer,also:inner};
}
type Exec={line:number;value:string;target:"program"|"script";cond?:Condition;args:string[];runner?:string};
type Ctx={section:number;cond?:Condition;last:boolean;stdinFromPipe:boolean;above?:{text:string;line:number};
 ports:DocumentPort[];effects:DocumentEffect[];holds:{line:number;reason:string}[];execs?:Exec[];form?:"fenced-command"|"step-command";
 vals?:Map<string,string>}; // rules/9: raw text of each variable's latest standalone assignment in the block
const base=(c:Ctx,w:{line:number},cond?:Condition)=>{const k=both(c.cond,cond);return {line:w.line,section:c.section,form:c.form??"fenced-command",...(k?{condition:k}:{})};};
const effect=(c:Ctx,line:number,kind:DocumentEffect["kind"],program:string,value?:string,cond?:Condition)=>{
 const k=both(c.cond,cond);
 if(!c.effects.some(e=>e.line===line&&e.kind===kind&&e.program===program))c.effects.push({line,section:c.section,kind,program,...(value?{value}:{}),...(k?{condition:k}:{})});
};
const hold=(c:Ctx,line:number,reason:string)=>{if(!c.holds.some(h=>h.line===line&&h.reason===reason))c.holds.push({line,reason});};
const base0=(p:string)=>p.replace(/^.*\//,"");

// Strips synopsis brackets and marks the words inside them as optional.
function bracketed(words:Word[]):{w:Word;optional:boolean}[]{
 let depth=0;const out:{w:Word;optional:boolean}[]=[];
 for(const w of words){
  let v=w.value,opened=0,closed=0;
  if(!w.quoted){while(v.startsWith("[")&&!/^\[[^\]]*\]\S/.test(v)){v=v.slice(1);opened++;}while(v.endsWith("]")&&!v.includes("[")){v=v.slice(0,-1);closed++;}}
  depth+=opened;
  if(v)out.push({w:{...w,value:v},optional:depth>0});
  depth=Math.max(0,depth-closed);
 }
 return out;
}
function stdout(c:Ctx,s:Simple,line:number,cond?:Condition){
 if(!c.last)return;
 if(s.redirects.some(r=>r.op.startsWith(">")&&!r.fd&&r.op!==">&"||r.op==="&>"))return;
 if(!c.ports.some(p=>p.line===line&&p.kind==="stdout"&&JSON.stringify(p.condition)===JSON.stringify(both(c.cond,cond))))
  c.ports.push({...base(c,{line},cond),direction:"out",kind:"stdout",value:"stdout"});
}
function redirects(c:Ctx,s:Simple){
 for(const r of s.redirects){
  if(r.heredoc||!r.target)continue;
  const t=r.target.value;
  if(/^(?:\/dev\/null|&?\d|-)$/.test(t)||r.op===">&"||r.op==="<&")continue;
  const inbound=r.op==="<"||r.op==="<<<";
  if(r.op==="<<<")continue;
  c.ports.push({...base(c,r.target),direction:inbound?"in":"out",kind:"cli-artifact",value:t,name:(r.fd??"")+r.op});
  if(!inbound)effect(c,s.words[0]?.line??s.line,"write","redirect",t);
 }
}
// Generic rule for programs without a table entry.
function generic(c:Ctx,program:Word,args:Word[],s:Simple){
 const items=bracketed(args);let i=0,sawFlag=false,printsStdout=false;
 while(i<items.length&&!items[i].w.quoted&&!items[i].optional&&/^[a-z][a-z0-9-]{0,30}$/.test(items[i].w.value)&&!fileish.test(items[i].w.value))i++;
 const seen=new Set<string>();
 for(;i<items.length;i++){
  const {w,optional}=items[i];const opt:Condition|undefined=optional?{kind:"optional",text:"optional",line:w.line}:undefined;
  let flag=w.value,value:Word|undefined;
  if(!w.quoted&&/^--?[A-Za-z][\w-]*=/.test(flag)){const k=flag.indexOf("=");value={...w,value:flag.slice(k+1)};flag=flag.slice(0,k);}
  if(!w.quoted&&/^--?[A-Za-z][\w.-]{0,40}$/.test(flag)||value){
   sawFlag=true;
   if(!value&&formatSwitches.test(flag)&&(!items[i+1]||/^--?[A-Za-z]/.test(items[i+1].w.value))){printsStdout=true;continue;}
   if(!value){
    const next=items[i+1];
    if(/^-[A-Za-z]{2,}$/.test(flag)||switches.test(flag)||!next||(!next.w.quoted&&/^--?[A-Za-z]/.test(next.w.value))||(next.optional&&!optional))continue;
    value=next.w;i++;
   }
   if(seen.has(flag)&&outFlags.has(flag)){hold(c,w.line,"repeated-output-flag");continue;}
   seen.add(flag);
   if(formatFlags.has(flag)){printsStdout=true;c.ports.push({...base(c,w,opt),direction:"in",kind:"cli-option",value:flag});continue;}
   if(outFlags.has(flag)){
    if(formatWord.test(value.value)&&!fileish.test(value.value)){printsStdout=true;continue;}
    c.ports.push({...base(c,value,opt),direction:"out",kind:"cli-artifact",value:value.value,name:flag});
    effect(c,program.line,"write",base0(program.value),value.value,opt);continue;
   }
   if(fileish.test(value.value)&&!url.test(value.value))c.ports.push({...base(c,value,opt),direction:"in",kind:"cli-artifact",value:value.value,name:flag});
   else c.ports.push({...base(c,w,opt),direction:"in",kind:"cli-option",value:flag});
   if(url.test(value.value))effect(c,program.line,"network",base0(program.value),shown(value.value),opt);
   continue;
  }
  void sawFlag;
  const kind=fileish.test(w.value)&&!url.test(w.value)?"cli-artifact":"cli-argument";
  c.ports.push({...base(c,w,opt),direction:"in",kind,value:shown(w.value)});
  if(url.test(w.value))effect(c,program.line,"network",base0(program.value),shown(w.value),opt);
 }
 const comment=[s.trailing,c.above&&c.above.line===s.line-1?c.above.text:undefined].filter(Boolean).join(" ");
 if(printsStdout||printWords.test(comment))stdout(c,s,program.line);
}
const positional=(args:Word[])=>args.filter(w=>w.quoted||!/^-/.test(w.value));
function artifact(c:Ctx,w:Word,direction:"in"|"out"){
 c.ports.push({...base(c,w),direction,kind:fileish.test(w.value)||direction==="out"?"cli-artifact":"cli-argument",value:w.value});
}
// rules/8: "$VAR" / ${VAR} / $VAR in command position, where VAR was assigned exactly one literal earlier in the block.
// Literal values may use $HOME (read as ~). Several literal assignments (branches): each candidate is read.
function resolveProgram(words:Word[],lits:Map<string,string[]|null>):Word[][]{
 const p=words[0];if(!p||!p.variable||p.subst)return [words];
 const m=/^"?\$\{?([A-Za-z_]\w*)\}?"?$/.exec(p.raw);const vs=m?lits.get(m[1]):undefined;
 // A value with spaces splits into words only when the expansion is unquoted.
 if(!vs?.length||(p.raw.startsWith("\"")&&vs.some(v=>v.includes(" "))))return [words];
 return vs.map(v=>[...v.split(" ").map(x=>({...p,value:x,raw:x,variable:false,quoted:false})),...words.slice(1)]);
}
// rules/8: an interpreter reading its program from a heredoc (python3 - <<'EOF'). A literal python body is read by the
// python reader at depth 1; a body with expansions, or for an interpreter with no reader, is held. Shell bodies were
// already parsed as commands by the grammar.
function heredocProgram(c:Ctx,s:Simple){
 const r=s.redirects.find(x=>x.body);const p=s.words[0];
 if(!r||!p)return;
 const name=base0(p.value);
 if(!/^(?:python[\d.]*|node|ruby|perl|php|deno|bun)$/.test(name))return;
 const first=s.words.slice(1).find(w=>w.quoted||!/^-./.test(w.value));
 if(first&&first.value!=="-")return;
 hold(c,p.line,"inline-code-not-modeled");
 const code=r.body!.quoted||!/[$`]/.test(r.body!.text)?r.body!.text:null;
 if(code!==null&&/^python/.test(name))c.effects.push({line:p.line,section:c.section,kind:"exec",program:`${name} <<`,value:`inline-python:${code}`});
 if(code!==null&&name==="node")c.effects.push({line:p.line,section:c.section,kind:"exec",program:`${name} <<`,value:`inline-javascript:${JSON.stringify({code,argv:[]})}`});
}
// rules/9: a shell word passed to an inline node program as process.argv[n]: its literal value, or only the fact that it
// names a .json file (directly, or through one standalone assignment in the block whose text ends in a literal .json name).
function jsArg(w:Word,vals?:Map<string,string>):{lit?:string;jsonFile?:boolean}{
 if(!w.variable&&!w.subst&&!/[$`]/.test(w.raw.replace(/'[^']*'/g,"")))return {lit:w.value};
 const m=/^"?\$\{?([A-Za-z_]\w*)\}?"?$/.exec(w.raw);const raw=m?vals?.get(m[1]):w.raw;
 return raw!==undefined&&!raw.includes("\u0001")&&/\/[\w.-]+\.json"?$/.test(raw)?{jsonFile:true}:{};
}
function command(c:Ctx,s:Simple,words:Word[]):void{
 const [program,...args]=words;
 if(!program)return;
 const name=base0(program.value);
 if(program.variable||program.subst){hold(c,program.line,"variable-program-not-resolved");effect(c,program.line,"exec",program.value);return;}
 if(quiet.has(name)&&!program.value.includes("/"))return;
 switch(name){
  case "sudo":effect(c,program.line,"permission","sudo");return command(c,s,args.filter((w,i)=>!(i===0&&w.value.startsWith("-"))));
  case "env":{let k=0;for(;k<args.length&&/^[A-Za-z_]\w*=/.test(args[k].value);k++){const v=args[k];c.ports.push({...base(c,v),direction:"in",kind:"env",value:v.value.split("=")[0]});effect(c,v.line,"env","env",v.value.split("=")[0]);}return command(c,s,args.slice(k));}
  case "export":for(const v of args){const n=v.value.split("=")[0];if(!/^[A-Za-z_]\w*$/.test(n))continue;c.ports.push({...base(c,v),direction:"in",kind:"env",value:n});effect(c,v.line,"env","export",n);if(v.subst)hold(c,v.line,"command-substitution-not-evaluated");if(secret.test(v.raw))effect(c,v.line,"secret","export",n);}return;
  case "eval":case "exec":case "xargs":hold(c,program.line,"dynamic-code-not-modeled");effect(c,program.line,"exec",name);return;
  case "source":case ".":{
   effect(c,program.line,"exec",name,args[0]?.value);if(args[0])artifact(c,args[0],"in");
   // rules/8: a sourced path must end in a literal file name; anything else (a variable, a substitution) is opaque.
   const a=args[0];if(a&&(a.subst||(a.variable&&!/\/[\w.-]+\.(?:sh|bash|zsh|env|conf|cfg|inc|lib)"?$/.test(a.raw))))hold(c,program.line,"dynamic-code-not-modeled");
   return;}
  case "cp":case "mv":case "ln":case "rsync":case "scp":{
   const p=positional(args);if(p.length<2){hold(c,program.line,"command-arguments-not-read");return;}
   for(const w of p.slice(0,-1))artifact(c,w,"in");artifact(c,p.at(-1)!,"out");effect(c,program.line,"write",name,p.at(-1)!.value);
   if(name==="scp"||name==="rsync"&&p.some(w=>/^[\w.-]+@?[\w.-]+:/.test(w.value)))effect(c,program.line,"network",name);
   return;}
  case "mkdir":case "touch":for(const w of positional(args))artifact(c,w,"out");effect(c,program.line,"write",name);return;
  case "rm":case "rmdir":case "unlink":effect(c,program.line,"delete",name,positional(args).map(w=>w.value).join(" "));return;
  case "chmod":case "chown":case "chgrp":effect(c,program.line,"permission",name,positional(args).slice(1).map(w=>w.value).join(" "));return;
  case "tee":for(const w of positional(args))artifact(c,w,"out");effect(c,program.line,"write","tee");stdout(c,s,program.line);return;
  case "curl":case "wget":{
   effect(c,program.line,"network",name);let wrote=false;
   for(let i=0;i<args.length;i++){
    const w=args[i],f=w.value;
    if(!w.quoted&&(f==="-o"||f==="--output"||(name==="wget"&&(f==="-O"||f==="-P")))&&args[i+1]){artifact(c,args[i+1],"out");effect(c,program.line,"write",name,args[i+1].value);wrote=true;i++;continue;}
    if(!w.quoted&&name==="curl"&&/^-[A-Za-z]*O[A-Za-z]*$/.test(f)){c.ports.push({...base(c,w),direction:"out",kind:"cli-artifact",value:"(remote file name)",name:f});effect(c,program.line,"write",name);wrote=true;continue;}
    if(!w.quoted&&curlSend.has(f)&&args[i+1]){c.ports.push({...base(c,w),direction:"out",kind:"cli-option",value:f});if(args[i+1].subst)hold(c,args[i+1].line,"command-substitution-not-evaluated");i++;continue;}
    if(!w.quoted&&curlValue.has(f)&&args[i+1]){c.ports.push({...base(c,w),direction:"in",kind:"cli-option",value:f});i++;continue;}
    if(!w.quoted&&f.startsWith("-"))continue;
    c.ports.push({...base(c,w),direction:"in",kind:"cli-argument",value:shown(f)});
   }
   if(name==="wget")wrote=true;
   if(!wrote)stdout(c,s,program.line);
   return;}
  case "git":{
   const sub=args.find(w=>!w.value.startsWith("-"))?.value??"";
   if(/^(?:add|commit|mv|rm|checkout|switch|reset|merge|rebase|init|restore|stash|tag|apply)$/.test(sub))effect(c,program.line,"write","git",sub);
   if(/^(?:pull|clone|fetch|push|submodule)$/.test(sub))effect(c,program.line,"network","git",sub);
   if(/^(?:pull|clone)$/.test(sub))effect(c,program.line,"write","git",sub);
   if(sub==="push")effect(c,program.line,"vcs-publish","git",sub);
   for(let i=0;i<args.length;i++){const f=args[i].value;if(!args[i].quoted&&/^(?:-m|--message|-b|-C)$/.test(f)&&args[i+1]){c.ports.push({...base(c,args[i]),direction:"in",kind:"cli-option",value:f});i++;}}
   if(/^(?:status|log|diff|show|branch|remote)$/.test(sub))stdout(c,s,program.line);
   return;}
  case "pip":case "pip3":case "pipx":case "npm":case "pnpm":case "yarn":case "brew":case "apt":case "apt-get":case "gem":case "cargo":case "conda":case "go":{
   const sub=args.find(w=>!w.value.startsWith("-"))?.value??"";
   if(/^(?:install|add|i|get|upgrade|update)$/.test(sub)){
    effect(c,program.line,"install",name);effect(c,program.line,"network",name);
    for(let i=0;i<args.length;i++){const w=args[i];
     if(!w.quoted&&/^(?:-r|--requirement|-c|--constraint)$/.test(w.value)&&args[i+1]){artifact(c,args[i+1],"in");i++;continue;}
     if(w.value===sub||w.value.startsWith("-"))continue;
     c.ports.push({...base(c,w),direction:"in",kind:"cli-argument",value:w.value});}
    return;}
   if(name==="npm"&&/^(?:run|exec|start|test)$/.test(sub)){effect(c,program.line,"exec","npm",sub);hold(c,program.line,"command-semantics-unverified");return;}
   effect(c,program.line,"exec",name,sub);hold(c,program.line,"command-semantics-unverified");return;}
  case "adb":{
   const sub=args[0]?.value;
   if(sub==="push"||sub==="pull"){const p=positional(args.slice(1));if(p.length<2){hold(c,program.line,"command-arguments-not-read");return;}for(const w of p.slice(0,-1))artifact(c,w,"in");artifact(c,p.at(-1)!,"out");effect(c,program.line,"write","adb",p.at(-1)!.value);return;}
   if(sub==="install"){effect(c,program.line,"install","adb");return;}
   if(sub==="shell"&&args.length>1)return command(c,s,args.slice(1));
   effect(c,program.line,"exec","adb",sub);hold(c,program.line,"command-semantics-unverified");return;}
  case "npx":case "bunx":case "uvx":{
   const rest=args.filter(w=>!w.value.startsWith("-"));
   if(rest[0]?.value==="skills"&&rest[1]?.value==="add"){effect(c,program.line,"install",name);effect(c,program.line,"network",name);for(const w of rest.slice(2))c.ports.push({...base(c,w),direction:"in",kind:"cli-argument",value:w.value});return;}
   effect(c,program.line,"network",name);if(!rest[0])return;
   effect(c,program.line,"exec",rest[0].value);hold(c,program.line,"command-semantics-unverified");
   return generic(c,rest[0],args.slice(args.indexOf(rest[0])+1),s);}
  case "uv":{
   if(args[0]?.value==="run")return runner(c,s,program,args.slice(1));
   if(/^(?:add|pip|sync|tool)$/.test(args[0]?.value??"")){effect(c,program.line,"install","uv");effect(c,program.line,"network","uv");return;}
   break;}
 }
 if(printing.has(name)&&!program.value.includes("/")){
  const p=args.filter(w=>w.quoted||!/^-/.test(w.value));
  if(name!=="echo"&&name!=="printf")for(const w of p)c.ports.push({...base(c,w),direction:"in",kind:fileish.test(w.value)&&!url.test(w.value)&&!(name==="grep"&&w===p[0])?"cli-artifact":"cli-argument",value:w.value});
  stdout(c,s,program.line);return;
 }
 if(runners.has(name)&&!program.value.includes("/"))return runner(c,s,program,args);
 // A program with no table entry: generic arguments, an exec effect and a hold.
 if(/install/.test(args.filter(w=>/^[a-z][a-z-]*$/.test(w.value)).slice(0,2).map(w=>w.value).join(" "))){effect(c,program.line,"install",name);effect(c,program.line,"network",name);}
 effect(c,program.line,"exec",program.value);hold(c,program.line,"command-semantics-unverified");
 c.execs?.push({line:program.line,value:program.value,target:"program",cond:c.cond,args:args.map(w=>w.value)});
 generic(c,program,args,s);
}
function runner(c:Ctx,s:Simple,program:Word,args:Word[]){
 const name=base0(program.value);let i=0;
 while(i<args.length&&!args[i].quoted&&/^-/.test(args[i].value)){
  const f=args[i].value;
  if(/^(?:-c|-e|--eval|-p|--print)$/.test(f)||(shells.has(name)&&/^-[a-z]*c$/.test(f))){
   hold(c,program.line,"inline-code-not-modeled");
   // A payload that is one literal word (single-quoted, or with no expansion) is kept for a depth-1 read by the verdict.
   const pay=args[i+1];const literal=pay&&!pay.subst&&(pay.raw.startsWith("'")||!/\$/.test(pay.value));
   const lang=/^python[\d.]*$/.test(name)&&f==="-c"?"python":shells.has(name)?"shell":name==="node"&&/^(?:-e|--eval|-p|--print)$/.test(f)?"javascript":null;
   const code=literal?pay.value:null;
   if(code!==null&&lang==="javascript")effect(c,program.line,"exec",`${name} ${f}`,`inline-javascript:${JSON.stringify({code,argv:args.slice(i+2).map(w=>jsArg(w,c.vals))})}`);
   else if(code!==null&&lang)effect(c,program.line,"exec",`${name} ${f}`,`inline-${lang}:${code}`);else effect(c,program.line,"exec",name);
   return;}
  if(f==="-m"&&args[i+1]){const mod=args[i+1];effect(c,program.line,"exec",`${name} -m ${mod.value}`);hold(c,program.line,"command-semantics-unverified");return generic(c,mod,args.slice(i+2),s);}
  i++;
 }
 const script=args[i];
 if(!script){
  if(shells.has(name)&&c.stdinFromPipe){hold(c,program.line,"dynamic-code-not-modeled");effect(c,program.line,"exec",name);return;}
  effect(c,program.line,"exec",name);hold(c,program.line,"command-semantics-unverified");return;
 }
 effect(c,script.line,"exec",script.value);hold(c,script.line,"command-semantics-unverified");
 c.execs?.push({line:script.line,value:script.value,target:"script",cond:c.cond,args:args.slice(i+1).map(w=>w.value),runner:name});
 generic(c,script,args.slice(i+1),s);
}

export function extractShell(sections:PortSection[],files?:Record<string,string>,selfName?:string){
 const ports:DocumentPort[]=[],bindings:DocumentBinding[]=[],effects:DocumentEffect[]=[],holds:{line:number;reason:string}[]=[];
 for(const s of sections){
  const local:DocumentPort[]=[];
  // Structural link evidence gathered while reading this section's commands.
  const sets:{name:string;line:number;cond?:Condition}[]=[],refs:{name:string;line:number;cond?:Condition}[]=[],pipes:DocumentBinding[]=[];
  // Per block: its line span, its command lines, and the lines of any cd that changes the working directory.
  type Block={start:number;end:number;commands:number[];cds:number[];step?:{list:number;n:number;after:string};cond?:Condition};
  const blocks:Block[]=[];const execs:Exec[]=[];
  // Units are fenced blocks plus inline commands named in numbered steps ("1. Run `bash scripts/x.sh`").
  type Unit={line:number;lang:string;intro:string;introLine?:number;body:{line:number;text:string}[];example?:boolean;cond?:Condition|null;step?:{list:number;n:number;after:string}};
  const units:Unit[]=[...(s.fences??[])];
  {let list=0,prevNumbered=false;
   for(const r of s.rows.filter(r=>r.kind==="line")){
    const num=/^\s*(\d+)[.)]\s+(.*)$/.exec(r.text);
    if(!num){if(r.text.trim())prevNumbered=false;continue;}
    if(!prevNumbered)list++;prevNumbered=true;
    const m=/^(.*?)\b(?:run|execute|call|invoke)\s+`([^`]+)`(.*)$|^(.*?)(?:运行|执行)\s*`([^`]+)`(.*)$/i.exec(num[2].replace(/\*\*/g,""));
    if(!m)continue;
    const pre=m[1]??m[4],code=(m[2]??m[5]).trim(),after=m[3]??m[6];
    if(!/^(?:[\w.-]*\/|~\/|(?:python3?|node|bash|sh|npx|uv|deno|ruby|perl|curl|git)\b|[\w.-]+\.(?:py|sh|js|ts|mjs)\b)/.test(code))continue;
    const own=/^\s*(if|when)\b([^,]{2,80}),/i.exec(pre);
    let cond:Condition|null|undefined=own?{kind:own[1].toLowerCase() as "if"|"when",text:`${own[1]}${own[2]}`.trim(),line:r.line}:undefined;
    const before=s.rows.filter(x=>x.kind==="line"&&x.line<r.line&&x.text.trim()).reverse();
    const lead=before.find(x=>!/^\s*(?:\d+[.)]|[-*])\s/.test(x.text));
    if(lead&&/[:：]\s*$/.test(lead.text.trim())){const lc=readCondition(lead.text.replace(/\*\*/g,""),lead.line);if(lc===null){holds.push({line:r.line,reason:"condition-not-read"});cond=both({kind:"unresolved",text:lead.text.trim(),line:lead.line},cond??undefined);}else cond=both(lc,cond??undefined);}
    units.push({line:r.line,lang:"bash",intro:pre,body:[{line:r.line,text:code}],example:exampleIntro.test(pre),cond,step:{list,n:Number(num[1]),after}});
   }}
  units.sort((a,b)=>a.line-b.line);
  for(const f of units){
   const block:Block={start:f.step?f.line-1:f.line,end:f.step?f.line+1:(f.body.at(-1)?.line??f.line)+1,commands:[] as number[],cds:[] as number[],...(f.step?{step:f.step}:{})};
   if(!shellLang.test(f.lang))continue;
   const example=s.example||exampleIntro.test(f.intro)||Boolean(f.example);
   const lines=f.body.map(b=>b.text);
   // An untagged block is read only when its first command starts with a runner, a path or a script file.
   if(f.lang===""){const first=lines.find(l=>l.trim()&&!l.trim().startsWith("#"))?.trim()??"";if(lines.some(l=>/[├└│─]/.test(l))||/^\S+\/$/.test(first)||!/^(?:\$ )?(?:[\w.-]*\/|~\/|(?:python3?|node|bash|sh|npx|uv|deno|ruby|perl|pip3?|npm|curl|git)\b|[\w.-]+\.(?:py|sh|js|ts|mjs)\b)/.test(first))continue;}
   const body=f.body.map(b=>({line:b.line,text:b.text.replace(/^(\s*)\$ /,"$1")}));
   const {chains,problems}=parseShell(body);
   for(const p of problems)holds.push(p);
   blocks.push(block);
   // Example commands are not modeled, but each one is held so that it is never read as safe.
   if(example){for(const ch of chains)for(const part of ch.parts)for(const simple of part.pipeline)if(simple.words.length||simple.assignments.length)holds.push({line:(simple.words[0]??simple.assignments[0]).line,reason:"example-command-not-modeled"});continue;}
   const fenceCond=f.step?f.cond:readCondition(f.intro.replace(/\*\*/g,""),f.introLine??f.line);
   if(fenceCond)block.cond=fenceCond;
   // rules/8: a variable assigned one literal in this block, used as a command name, is that command.
   const lits=new Map<string,string[]|null>();const vals=new Map<string,string>();
   for(const ch of chains){
    const commentCond=ch.comment?readCondition(ch.comment.text,ch.comment.line):undefined;
    if(fenceCond===null||commentCond===null){for(const part of ch.parts)for(const simple of part.pipeline)holds.push({line:simple.line,reason:"condition-not-read"});continue;}
    const outer=both(fenceCond,commentCond);
    const prior:string[]=[];let chainCond:Condition|undefined;
    for(const part of ch.parts){
     const text=part.pipeline.map(x=>[...x.assignments,...x.words].map(w=>w.raw).join(" ")).join(" | ");
     if(part.connector==="||"&&/^(?:true|:)$/.test(text.trim()))continue;
     if(part.connector)chainCond={kind:part.connector==="&&"?"only-after":"if",text:`\`${prior.join(" ")}\` ${part.connector==="&&"?"succeeds":"fails"}`,line:ch.line};
     prior.push(prior.length?`${part.connector} ${text}`:text);
     part.pipeline.forEach((simple,k)=>{
      const ctx:Ctx={section:s.line,cond:both(outer,chainCond),last:k===part.pipeline.length-1&&!ch.captured,stdinFromPipe:k>0,above:ch.comment,ports:local,effects,holds,execs,form:f.step?"step-command":"fenced-command",vals};
      if(simple.words.length)block.commands.push(simple.words[0].line);
      if(/^(?:cd|pushd|popd)$/.test(simple.words[0]?.value??""))block.cds.push(simple.words[0].line);
      // A pipe joins the previous command's stdout to this command's stdin: a stream link, not a file link.
      const prev=part.pipeline[k-1];
      if(prev?.words.length&&simple.words.length)pipes.push({value:"stdout->stdin",lines:[prev.words[0].line,simple.words[0].line],via:"pipe",...(ctx.cond?{conditions:[ctx.cond]}:{})});
      // Only a standalone assignment or export persists to later commands; a prefix assignment scopes one command.
      if(!simple.words.length)for(const a of simple.assignments)sets.push({name:a.value.split("=")[0],line:a.line,cond:ctx.cond});
      if(simple.words[0]?.value==="export")for(const w of simple.words.slice(1))if(/^[A-Za-z_]\w*=/.test(w.value))sets.push({name:w.value.split("=")[0],line:w.line,cond:ctx.cond});
      for(const w of [...simple.assignments,...simple.words,...simple.redirects.map(r=>r.target).filter((t):t is Word=>Boolean(t))])
       for(const m of w.raw.replace(/'[^']*'/g,"").matchAll(/\$\{?([A-Za-z_]\w*)/g))refs.push({name:m[1],line:w.line,cond:ctx.cond});
      for(const a of simple.assignments){const n=a.value.split("=")[0];local.push({...base(ctx,a),direction:"in",kind:"env",value:n});effect(ctx,a.line,"env","assignment",n);if(a.subst)hold(ctx,a.line,"command-substitution-not-evaluated");if(secret.test(a.raw))effect(ctx,a.line,"secret","assignment",n);}
      for(const w of simple.words)if(w.subst)hold(ctx,w.line,"command-substitution-not-evaluated");
      if(simple.words.length&&secret.test(simple.words.map(w=>w.raw).join(" ")))effect(ctx,simple.line,"secret",simple.words[0].value);
      const decl=/^(?:local|declare|typeset|export|readonly)$/.test(simple.words[0]?.value??"")?simple.words.slice(1).filter(w=>/^[A-Za-z_]\w*=/.test(w.value)):[];
      // Variables set by read / mapfile / getopts / printf -v take runtime values: never a literal command.
      if(/^(?:read|mapfile|readarray|getopts|printf)$/.test(simple.words[0]?.value??""))for(const w of simple.words.slice(1))if(/^[A-Za-z_]\w*$/.test(w.value))lits.set(w.value,null);
      for(const a of [...(simple.words.length?[]:simple.assignments),...decl]){const n=a.value.split("=")[0];const v=a.value.slice(n.length+1).replace(/\$\{?HOME\}?(?![\w])/g,"~");const prev=lits.get(n);
       vals.set(n,a.subst&&!/\.json"?$/.test(a.raw)?"\u0001":a.raw.slice(a.raw.indexOf("=")+1));
       if(v==="")continue; // an empty value runs no command
       lits.set(n,prev===null||a.subst||!/^[\w.\/~+-]+(?: [\w.\/~+=-]+)*$/.test(v)?null:[...new Set([...(prev??[]),v])]);}
      for(const words of resolveProgram(simple.words,lits))command(ctx,simple,words);
      heredocProgram(ctx,simple);
      redirects(ctx,simple);
     });
    }
   }
  }
  // A step that documents its own output: content ("to print the recognized text") or only a format ("(JSON output)").
  for(const b of blocks.filter(b=>b.step&&b.commands.length===1)){
   const line=b.commands[0];
   if(local.some(p=>p.line===line&&p.kind==="stdout")||local.some(p=>p.line===line&&p.direction==="out"&&/^\d*(?:>|>>|&>)$/.test(p.name??"")))continue;
   const content=/\bto (?:print|output|return|show|list|display)\s+(the [^.;,()]{3,80})/i.exec(b.step!.after);
   const format=/\((json|csv|yaml|markdown|text)\s+output\)|\boutputs?\s+(json|csv|yaml)\b/i.exec(b.step!.after);
   if(content)local.push({line,section:s.line,direction:"out",kind:"stdout",value:"stdout",form:"step-command",content:content[1].trim(),...(b.cond?{condition:b.cond}:{})});
   else if(format)local.push({line,section:s.line,direction:"out",kind:"stdout",value:"stdout",form:"step-command",content:"format-only",format:(format[1]??format[2]).toLowerCase(),...(b.cond?{condition:b.cond}:{})});
  }
  // A link needs exactly one earlier producer of the same value; two or more are held, never guessed.
  const sectionLinks:DocumentBinding[]=[];
  const link=(value:string,producers:{line:number;cond?:Condition}[],consumer:{line:number;cond?:Condition},via?:"exec"|"variable")=>{
   const earlier=producers.filter(p=>p.line<consumer.line);
   if(earlier.length>1){if(!holds.some(h=>h.line===consumer.line&&h.reason==="binding-producer-ambiguous"))holds.push({line:consumer.line,reason:"binding-producer-ambiguous"});return;}
   if(earlier.length!==1)return;
   const conditions=[earlier[0].cond,consumer.cond].filter((c):c is Condition=>Boolean(c));
   sectionLinks.push({value,lines:[earlier[0].line,consumer.line],...(conditions.length?{conditions}:{}),...(via?{via}:{})});
  };
  // An explicit prose write of a backticked file ("Save the table to `x.md`") is an output; what content reaches it stays unresolved.
  for(const r of s.example?[]:s.rows.filter(r=>r.kind==="line")){
   const m=/^(?:\d+\.\s*|[-*]\s*)?(?:\*\*)?(?:save|write)\b([^`]{0,60}?)`([^`\s]{1,80}\.[A-Za-z0-9]{1,8})`/i.exec(r.text.trim());
   // "Save output using `tool.py`" names the tool, not the destination.
   if(!m||/\b(?:using|with|via|by|from|run)\s*$/i.test(m[1]))continue;
   // A list item takes the condition of the lead-in line that introduces its list; an unreadable lead-in leaves it unmodeled.
   let cond=readCondition(r.text,r.line);
   if(/^\s*(?:\d+\.|[-*])\s/.test(r.text)){
    const before=s.rows.filter(x=>x.kind==="line"&&x.line<r.line&&x.text.trim()).reverse();
    const lead=before.find(x=>!/^\s*(?:\d+\.|[-*])\s/.test(x.text));
    if(lead&&/[:：]\s*$/.test(lead.text.trim())&&!s.rows.some(x=>x.line>lead.line&&x.line<r.line&&x.kind!=="line")){
     const leadCond=readCondition(lead.text.replace(/\*\*/g,""),lead.line);
     if(leadCond===null){holds.push({line:r.line,reason:"condition-not-read"});continue;}
     cond=both(leadCond,cond??undefined);
    }
   }
   if(cond===null)continue;
   local.push({line:r.line,section:s.line,direction:"out",kind:"cli-artifact",value:m[2],form:"prose-write",...(cond?{condition:cond}:{})});
  }
  const proseWrites=new Set(local.filter(p=>p.form==="prose-write").map(p=>p.line));
  const fileOut=(v:string)=>local.filter(o=>o.direction==="out"&&o.kind==="cli-artifact"&&o.value===v).map(o=>({line:o.line,cond:o.condition}));
  for(const p of local.filter(p=>p.direction==="in"&&p.kind==="cli-artifact")){
   link(p.value,fileOut(p.value),{line:p.line,cond:p.condition});
   const made=sectionLinks.at(-1);
   if(made&&made.lines[1]===p.line&&made.value===p.value&&proseWrites.has(made.lines[0]))made.content="unresolved";
  }
  // A produced file that is later run is an execution target. A bare name is looked up on PATH; a relative
  // path resolves only in the same block with no cd in between; an absolute or home path resolves anywhere.
  const blockOf=(line:number)=>blocks.findIndex(b=>line>b.start&&line<b.end);
  const norm=(v:string)=>v.replace(/^\.\//,"");
  for(const e of execs){
   const v=norm(e.value),absolute=/^(?:\/|~\/)/.test(v);
   const producers=local.filter(o=>o.direction==="out"&&o.kind==="cli-artifact"&&o.form!=="prose-write"&&norm(o.value)===v&&o.line<e.line);
   if(!producers.length)continue;
   if(e.target==="program"&&!e.value.includes("/")){if(!holds.some(h=>h.line===e.line&&h.reason==="exec-target-path-lookup-unresolved"))holds.push({line:e.line,reason:"exec-target-path-lookup-unresolved"});continue;}
   if(!absolute){
    const b=blockOf(e.line);
    const same=producers.filter(p=>blockOf(p.line)===b&&!blocks[b]?.cds.some(c=>c>p.line&&c<e.line));
    if(same.length!==producers.length||!same.length){holds.push({line:e.line,reason:"exec-target-working-directory-unresolved"});continue;}
   }
   if(producers.length>1){holds.push({line:e.line,reason:"binding-producer-ambiguous"});continue;}
   const p=producers[0];
   const persists=p.condition?.kind==="once"&&e.cond?.kind!=="once";
   sectionLinks.push({value:p.value,lines:[p.line,e.line],via:"exec",...(e.cond?{conditions:[e.cond]}:{}),...(p.condition?{producerCondition:p.condition}:{}),...(persists?{persistence:"unresolved" as const}:{})});
   if(persists)holds.push({line:e.line,reason:"exec-target-persistence-unresolved"});
  }
  // A prose line that explicitly cites a command's output ("use the output as ...") names the nearest earlier
  // block in the section. The edge needs that block to hold one command with one modeled stdout and a compatible branch.
  for(const r of s.example?[]:s.rows.filter(r=>r.kind==="line")){
   const m=anaphor.exec(r.text);
   if(!m||/\b(?:do not|don't|never|not)\b[^.]{0,20}$/i.test(r.text.slice(0,m.index)))continue;
   const at=(reason:string)=>{if(!holds.some(h=>h.line===r.line&&h.reason===reason))holds.push({line:r.line,reason});};
   // In a numbered list, "the output" names the previous step's command, and only when no other step in the list runs one.
   const num=/^\s*(\d+)[.)]\s/.exec(r.text);
   const stepBlock=num?blocks.find(b=>b.step&&b.start<r.line&&b.end>r.line):undefined;
   const listId=stepBlock?.step?.list??(num?blocks.filter(b=>b.step&&b.end<=r.line).at(-1)?.step?.list:undefined);
   const sameList=num?blocks.filter(b=>b.step&&b.step.list===listId&&b.end<=r.line&&!s.rows.some(x=>x.kind==="line"&&x.line>b.start&&x.line<r.line&&x.text.trim()&&!/^\s*(?:\d+[.)]|[-*])\s|^\s{2,}/.test(x.text))):[];
   let prior=blocks.filter(b=>b.end<=r.line).at(-1);
   if(sameList.length){
    if(sameList.length>1||Number(num![1])!==sameList[0].step!.n+1){at("value-reference-ambiguous");continue;}
    prior=sameList[0];
   }else if(prior?.step&&num){at("value-reference-ambiguous");continue;}
   if(!prior){at("value-reference-producer-not-modeled");continue;}
   const pBlock=prior;
   let outs=local.filter(p=>p.kind==="stdout"&&p.direction==="out"&&p.line>pBlock.start&&p.line<pBlock.end);
   const branch=/^\s*(?:[-*]\s*|\d+[.)]\s*)?(?:otherwise|else|if not|否则)\b/i.test(r.text)||/^\s*(?:[-*]\s*|\d+[.)]\s*)?(?:if|when)\b/i.test(r.text);
   if(branch&&(outs[0]?.condition||pBlock.cond)){at("value-reference-branch-incompatible");continue;}
   // A step command whose stdout is not redirected and not documented: the explicit reference documents that it has output, not what it contains.
   if(!outs.length&&pBlock.step&&pBlock.commands.length===1&&!local.some(p=>p.line===pBlock.commands[0]&&p.direction==="out"&&/^\d*(?:>|>>|&>)$/.test(p.name??""))){
    const port:DocumentPort={line:pBlock.commands[0],section:s.line,direction:"out",kind:"stdout",value:"stdout",form:"step-command",content:"unresolved",evidence:{line:r.line,text:m[0]},...(pBlock.cond?{condition:pBlock.cond}:{})};
    local.push(port);outs=[port];
   }
   if(!outs.length){at("value-reference-producer-not-modeled");continue;}
   if(pBlock.commands.length!==1||outs.length!==1){at("value-reference-ambiguous");continue;}
   const p=outs[0];
   local.push({line:r.line,section:s.line,direction:"in",kind:"value-reference",value:"stdout",form:"prose"});
   sectionLinks.push({value:"stdout",lines:[p.line,r.line],via:"value",cite:m[0],...(p.condition?{conditions:[p.condition]}:{})});
   // What the referencing step makes from the value: "and present a summary", "and save ... to `file`".
   const rest=r.text.slice((m.index??0)+m[0].length);
   const made=/\b(?:and|then)\s+(?:present|return|show|report|give)\s+((?:a|an|the)\s+[^.;,]{3,60})/i.exec(rest);
   const saved=/\b(?:and|then)\s+(?:save|write)\b[^`]{0,60}?`([^`\s]{1,80}\.[A-Za-z0-9]{1,8})`/i.exec(rest);
   if(made)local.push({line:r.line,section:s.line,direction:"out",kind:"workflow-field",value:made[1].trim(),form:"prose-step"});
   if(saved)local.push({line:r.line,section:s.line,direction:"out",kind:"cli-artifact",value:saved[1],form:"prose-write"});
  }
  // A package-local script that the document runs is read statically (never executed) for the invoked arguments.
  // A bare program name is a PATH lookup and an absolute or home path is outside the package: neither is read.
  // A script at an absolute or home path is outside the package and cannot be read: a hard hold, not a skip.
  // Python scripts are read by the package inventory (package-scan.ts, python-flow.ts), not here.
  if(files)for(const e of execs){
   let v=e.value.replace(/^\.\//,"");
   // rules/7: the skill's own install path (~/.claude/skills/<own name>/..., ~/.hermes/skills/<own name>/...) is this
   // package. Only the skill's own declared name maps, and a subpath with "..", "." or empty segments does not.
   const own=selfName?/^(?:~|\$HOME|\$\{HOME\})\/\.(?:claude|hermes|agents|openclaw)\/skills\/([^\/]+)\/(.+)$/.exec(v):null;
   if(own&&own[1]===selfName&&own[2].split("/").every(seg=>seg!==""&&seg!=="."&&seg!==".."))v=own[2];
   const at=(reason:string)=>{if(!holds.some(h=>h.line===e.line&&h.reason===reason))holds.push({line:e.line,reason});};
   if(/^(?:\/|~)/.test(v)){if(e.target==="script"||e.runner||/\.(?:sh|bash|zsh|py|js|mjs|cjs|ts|rb|pl|php|ps1)$/.test(v))at("script-path-outside-package");continue;}
   if((e.target==="program"&&!e.value.includes("/"))||/[$<>{}]/.test(v))continue;
   const text=files[v];
   if(text===undefined){at("package-script-missing");continue;}
   if(/\.pyw?$/.test(v)||/^python/.test(e.runner??""))continue;
   // rules/9: JS/TS files are read by the package inventory (js-flow.ts), like Python.
   if(/\.(?:[mc]?js|jsx|[mc]?ts|tsx)$/.test(v)||/^(?:node|deno|bun|tsx|ts-node)$/.test(e.runner??""))continue;
   if(!(/\.(?:sh|bash)$/.test(v)||/^(?:bash|sh)$/.test(e.runner??""))){at("script-language-not-modeled");continue;}
   const r=analyzeScript(v,text,e.args);
   if(r.problem||!r.derivation){
    at(r.problem?.reason??"script-flow-not-modeled");
    if(r.effects?.length)for(const f of effects)if(f.line===e.line&&f.kind==="exec"&&f.section===s.line)f.scriptEffects=r.effects;
    continue;}
   for(const h of r.derivation.holds)at(h.reason);
   for(const f of effects)if(f.line===e.line&&f.kind==="exec"&&f.section===s.line)f.derivation=r.derivation;
   for(const p of local)if(p.line===e.line&&p.kind==="stdout"&&p.direction==="out")p.derivation=r.derivation;
  }
  for(const r of refs)link(r.name,sets.filter(a=>a.name===r.name),r,"variable");
  sectionLinks.push(...pipes);
  bindings.push(...sectionLinks.sort((a,b)=>a.lines[1]-b.lines[1]||a.lines[0]-b.lines[0]));
  ports.push(...local);
 }
 return {ports,bindings,effects,holds};
}
