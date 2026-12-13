// Static reading of a package-local shell script for one invocation: which data sources reach its stdout.
// Nothing is executed. The reader models a small subset of bash (assignments, command substitution of known
// filters and curl/wget, if/elif/else on [[ ]] tests, an argument loop over "$1", exit, echo/printf/jq output).
// Anything else makes the whole script unmodeled, so that unknown behavior is never read as safe.

// branch: "success" for a command's own result when it has an `||` fallback, "fallback" for the fallback's result.
// A credential source carries the variable's name, never its value.
export type Source={kind:"remote-response"|"local-clock"|"environment"|"file"|"literal"|"credential";line:number;detail?:string;branch?:"success"|"fallback";provenance?:"unresolved"};
// source.kind "unresolved": the header value has no environment origin (an argument, a literal, a file or a command);
// line is then the header line and name the header's variable. The value itself is never recorded.
export type CredentialFlow={name:string;role:"credential";source:{kind:"environment"|"unresolved";line:number};sinks:{kind:"auth-header"|"stdout";line:number}[]};
export type Derivation={file:string;sources:Source[];credentials:{name:string;line:number}[];credentialFlows:CredentialFlow[];holds:{line:number;reason:string}[];
 fallbacks:{line:number;text:string}[];preconditions:{line:number;text:string}[];stdoutLines:number[]};
// effects: when the script is not modeled, the dynamic constructs that stopped it are still reported as effects
// (eval and backticks run text as code; source runs another file in this shell), alongside the hold.
export type ScriptEffect={line:number;kind:"dynamic-exec"|"source";program:"eval"|"backtick"|"source"};
export type ScriptResult={derivation?:Derivation;problem?:{line:number;reason:string};effects?:ScriptEffect[]};

// vars: the script variables a value passed through (name -> assignment line), so a credential with no
// environment origin can be followed to stdout without keeping its value.
type Val={consts:Set<string>|null;sources:Map<string,Source>;envs:Map<string,number>;vars?:Map<string,number>};
const unknown=():Val=>({consts:null,sources:new Map(),envs:new Map()});
const constant=(v:string):Val=>({consts:new Set([v]),sources:new Map(),envs:new Map()});
const merge=(a:Val,b:Val):Val=>({consts:a.consts&&b.consts?new Set([...a.consts,...b.consts]):null,
 sources:new Map([...a.sources,...b.sources]),envs:new Map([...a.envs,...b.envs]),vars:new Map([...(a.vars??[]),...(b.vars??[])])});
const filters=/^(?:echo|printf|jq|sed|awk|grep|egrep|cut|tr|head|tail|sort|uniq|wc|date|cat|base64|xargs)$/;
const unsupported=/(?:^|[\s;|&(])(?:eval|source|for|until|select|function|trap|exec)\s|^\s*\.\s|<<|\b\w+\s*\(\)\s*\{|`/;
const refs=(s:string)=>[...s.replace(/'[^']*'/g,"").matchAll(/\$\{?([A-Za-z_]\w*)/g)].map(m=>m[1]);
const unquote=(s:string)=>s.trim().replace(/^"([\s\S]*)"$/,"$1").replace(/^'([\s\S]*)'$/,"$1");
// Splits on a separator outside quotes and $( ) / [[ ]] groups.
function split(text:string,sep:RegExp):string[]{
 const out:string[]=[];let depth=0,q="",cur="";
 for(let i=0;i<text.length;i++){
  const c=text[i];
  if(q){cur+=c;if(c===q&&text[i-1]!=="\\")q="";continue;}
  if(c==="'"||c==="\""){q=c;cur+=c;continue;}
  if(text.startsWith("$(",i)||text.startsWith("[[",i)){depth++;cur+=text.slice(i,i+2);i++;continue;}
  if(depth&&c==="("){depth++;cur+=c;continue;}
  if(depth&&(c===")"||text.startsWith("]]",i))){depth--;cur+=c===")"?c:"]]";if(c!==")")i++;continue;}
  const m=depth?null:sep.exec(text.slice(i));
  if(m&&m.index===0){out.push(cur);cur="";i+=m[0].length-1;continue;}
  cur+=c;
 }
 out.push(cur);return out.map(s=>s.trim()).filter(Boolean);
}

export function analyzeScript(file:string,text:string,args:string[]):ScriptResult{
 // Logical lines: comments dropped, backslash continuations joined onto their first line.
 const lines:{line:number;text:string}[]=[];
 text.split(/\r?\n/).forEach((t,i)=>{
  const prev=lines.at(-1);
  if(prev&&prev.text.endsWith("\\")){prev.text=prev.text.slice(0,-1)+" "+t.trim();return;}
  if(!t.trim()||/^\s*#/.test(t))return;
  lines.push({line:i+1,text:t.trim()});
 });
 const masked=(t:string)=>" "+t.replace(/'[^']*'/g,"''").replace(/"(?:[^"\\]|\\.)*"/g,q=>/\$\(|`/.test(q)?q:"\"\"");
 const stop=lines.find(l=>unsupported.test(masked(l.text)));
 if(stop){
  const effects:ScriptEffect[]=[];
  for(const l of lines){const t=masked(l.text);
   if(/(?:^|[\s;|&(])eval\s/.test(t))effects.push({line:l.line,kind:"dynamic-exec",program:"eval"});
   if(/`/.test(t))effects.push({line:l.line,kind:"dynamic-exec",program:"backtick"});
   if(/(?:^|[\s;|&(])(?:source|\.)\s+\S/.test(t)&&/^\s*(?:source|\.)\s/.test(l.text))effects.push({line:l.line,kind:"source",program:"source"});}
  return {problem:{line:stop.line,reason:"script-flow-not-modeled"},effects};
 }
 const env=new Map<string,Val>();
 const get=(n:string,line:number):Val=>env.get(n)??{consts:null,sources:new Map(),envs:new Map([[n,line]])};
 const unresolvedCreds:{name:string;line:number;vars:Set<string>}[]=[];
 const credentials=new Map<string,number>(),headerUses=new Map<string,number[]>(),holds:{line:number;reason:string}[]=[],fallbacks:{line:number;text:string}[]=[],preconditions:{line:number;text:string}[]=[];
 const out:{line:number;val:Val}[]=[];
 // A frame is a guard: true (taken), false (not taken) or null (unknown).
 type Frame={kind:"if"|"while"|"case"|"arm";line:number;text:string;taken:boolean|null;done?:boolean;dead?:boolean;branches?:number;exits?:number;hasElse?:boolean;lines?:number[]};
 const stack:Frame[]=[];
 const live=()=>stack.every(f=>f.taken!==false&&!f.dead);
 const certain=()=>stack.every(f=>f.taken===true);
 const valueOf=(expr:string,line:number):Val=>{
  const e=expr.trim();
  const ar=/^\$\(\(([\s\S]*)\)\)$/.exec(e);
  if(ar){let v:Val=constant("");for(const n of new Set(ar[1].match(/[A-Za-z_]\w*/g)??[]))v=merge(v,get(n,line));return {...v,consts:null};}
  const sub=/^\$\(([\s\S]*)\)$/.exec(e);
  if(sub){const r=command(sub[1],line);if(!r.ok)throw {line,reason:"script-flow-not-modeled"};return r.val;}
  const copy=/^"?\$\{?([A-Za-z_]\w*)\}?"?$/.exec(e);
  if(copy)return get(copy[1],line);
  let v:Val|undefined;
  for(const n of refs(e)){const x=get(n,line);v=v?merge(v,x):x;}
  if(!v)return constant(unquote(e));
  return {...v,consts:null};
 };
 // Output of a command or pipeline, and whether it is a modeled form.
 const command=(text:string,line:number):{val:Val;ok:boolean;stdout:boolean}=>{
  const alts=split(text,/^\|\|/);
  let val:Val|undefined;
  const tag=(v:Val,branch:"success"|"fallback"):Val=>({...v,sources:new Map([...v.sources].map(([k,s])=>[`${k}:${branch}`,{...s,branch}]))});
  alts.forEach((alt,k)=>{
   const r=pipeline(alt,line);
   if(k===0){val=alts.length>1?tag(r.val,"success"):r.val;return;}
   fallbacks.push({line,text:alt});
   // The fallback's value is its own source: a literal stays local and never inherits the first command's provenance.
   let fb=r.val;
   if(!fb.sources.size&&!fb.envs.size&&fb.consts)fb={...fb,sources:new Map([[`literal@${line}`,{kind:"literal",line,detail:[...fb.consts].join("|")}]])};
   val=merge(val!,{...tag(fb,"fallback"),consts:null});
  });
  const first=pipeline(alts[0],line);
  return {val:val??unknown(),ok:first.ok,stdout:first.stdout};
 };
 const pipeline=(text:string,line:number):{val:Val;ok:boolean;stdout:boolean}=>{
  let val:Val=constant("");let ok=true,stdout=true;
  for(const stage of split(text,/^\|(?!\|)/)){
   const words=stage.match(/"(?:[^"\\]|\\.)*"|'[^']*'|\S+/g)??[];
   const prog=words[0]??"";
   // stdout leaves the pipeline when it is redirected to a file, /dev/null or stderr (2> redirects only stderr).
   if(/(?:^|\s)(?:1?>>?|&>)\s*\S/.test(stage))stdout=false;
   if(prog==="curl"||prog==="wget"){
    const url=words.slice(1).map(unquote).find(w=>/^(?:https?:)?\/\/|^\$\{?API/.test(w)||/^\$\{?\w+\}?\//.test(w))??words.slice(1).map(unquote).find(w=>!w.startsWith("-"))??"";
    for(let i=1;i<words.length;i++){
     const w=unquote(words[i]);
     if(/^(?:-H|--header|-u|--user)$/.test(words[i-1]??"")||/authorization|bearer|token/i.test(w))
      for(const n of refs(w)){
       const v=get(n,line);
       for(const [e,l] of v.envs){credentials.set(e,l);headerUses.set(e,[...(headerUses.get(e)??[]),line]);}
       // Inline or assembled through a variable, a header value with no environment origin (an argument, a literal,
       // a file, a command or a remote response) has unresolved credential provenance, even when its value is known.
       if(v.sources.size||!v.envs.size){
        if(!holds.some(h=>h.line===line))holds.push({line,reason:"credential-provenance-unresolved"});
        // pipeline() may read the same command twice (its fallback pass); record each header once.
        if(!unresolvedCreds.some(c=>c.name===n&&c.line===line))unresolvedCreds.push({name:n,line,vars:new Set([n,...(v.vars?.keys()??[])])});
       }
      }
    }
    const target=url.replace(/\$\{?(\w+)\}?/g,(_,n)=>{const c=get(n,line).consts;return c&&c.size===1?[...c][0]:`$${n}`;});
    val={consts:null,sources:new Map([[`remote@${line}`,{kind:"remote-response",line,detail:target}]]),envs:new Map()};
    if(words.some(w=>/^-[A-Za-z]*o$|^--output$|^-O$/.test(w)))stdout=false;
    continue;
   }
   if(prog==="date"){val={consts:null,sources:new Map([[`clock@${line}`,{kind:"local-clock",line}]]),envs:new Map()};continue;}
   if(!filters.test(prog)){ok=false;val=unknown();continue;}
   let v:Val=prog==="echo"||prog==="printf"?constant(words.slice(1).map(unquote).join(" ")):val;
   for(const n of refs(stage)){const x=get(n,line);v=merge({...v,consts:null},x);}
   if(prog!=="echo"&&prog!=="printf")v={...merge(v,val),consts:null};
   if(prog==="cat"&&words.slice(1).some(w=>!w.startsWith("-")&&!w.startsWith("$")&&!w.startsWith("\""))){
    const f=words.slice(1).find(w=>!w.startsWith("-"))!;v.sources.set(`file@${line}`,{kind:"file",line,detail:unquote(f)});
   }
   val=v;
  }
  return {val,ok,stdout};
 };
 // Evaluates a [[ ]] test when every variable in it has known constant values; otherwise null.
 const test=(t:string,line:number):boolean|null=>{
  const m=/^\[\[\s*([\s\S]*?)\s*\]\]$/.exec(t.trim());
  if(!m)return null;
  const body=m[1];
  if(/^\$#\s+-gt\s+0$/.test(body))return args.length>0?null:false;
  const one=(e:string):boolean|null=>{
   let x=/^-(z|n)\s+"?\$\{?(\w+)\}?"?$/.exec(e);
   if(x){const c=get(x[2],line).consts;if(!c)return null;const empty=[...c].map(v=>v==="");if(empty.every(Boolean))return x[1]==="z";if(empty.every(b=>!b))return x[1]==="n";return null;}
   x=/^"?\$\{?(\w+)\}?"?\s+(-eq|-ne|==|=|!=)\s+"?([^"\s]*)"?$/.exec(e);
   if(x){const c=get(x[1],line).consts;if(!c||c.size!==1)return null;const v=[...c][0];const eq=v===x[3];return x[2]==="-ne"||x[2]==="!="?!eq:eq;}
   return null;
  };
  const ors=body.split(/\s*\|\|\s*/);
  if(ors.length>1){const r=ors.map(one);return r.some(v=>v===true)?true:r.every(v=>v===false)?false:null;}
  const ands=body.split(/\s*&&\s*/);const r=ands.map(one);
  return r.some(v=>v===false)?false:r.every(v=>v===true)?true:null;
 };
 const assign=(name:string,expr:string,line:number,guard:boolean|null)=>{
  if(guard===false||!live())return;
  const v=valueOf(expr,line);
  const sure=guard===true&&certain();
  const nv=sure||!env.has(name)&&guard===true?v:merge(env.get(name)??constant(""),v);
  env.set(name,{...nv,vars:new Map([...(nv.vars??[]),[name,line]])});
 };
 const statement=(text:string,line:number,guard:boolean|null=true):boolean=>{
  const and=split(text,/^&&/);
  if(and.length===2&&/^\[\[/.test(and[0])){const g=test(and[0],line);return statement(and[1],line,g===null?null:g&&guard);}
  for(const part of split(text,/^;/)){
   const a=/^([A-Za-z_]\w*)=([\s\S]*)$/.exec(part);
   if(a){assign(a[1],a[2],line,guard);continue;}
   if(/^(?:set|shift|true|:|local|readonly|export)\b/.test(part)){
    const ex=/^export\s+([A-Za-z_]\w*)=([\s\S]*)$/.exec(part);if(ex)assign(ex[1],ex[2],line,guard);continue;}
   if(/^exit\b/.test(part)){
    if(!live()||guard===false)continue;
    if(guard===null){preconditions.push({line,text});continue;}
    if(!exitHere())return false;
    continue;
   }
   if(!live()||guard===false)continue;
   const r=command(part,line);
   if(!r.ok)throw {line,reason:"script-flow-not-modeled"};
   if(r.stdout)out.push({line,val:r.val});
  }
  return true;
 };
 // An exit on the current path: final when every enclosing guard is taken; otherwise it ends the innermost
 // unknown branch, and the output after it needs that branch not to be taken (a precondition).
 function exitHere():boolean{
  const f=[...stack].reverse().find(x=>x.taken===null);
  if(!f)return false;
  f.dead=true;
  if(f.kind==="if")f.exits=(f.exits??0)+1;
  preconditions.push({line:f.line,text:f.text});
  return true;
 }
 try{
  for(const {line,text:t} of lines){
   let m:RegExpExecArray|null;
   if((m=/^(if|elif)\s+(\[\[[\s\S]*?\]\])\s*(?:;\s*then)?$/.exec(t))){
    const g=test(m[2],line);
    if(m[1]==="if")stack.push({kind:"if",line,text:t,taken:g,done:g===true,branches:1,exits:0,lines:[line]});
    else{const f=stack.at(-1);if(f?.kind!=="if")throw {line,reason:"script-flow-not-modeled"};
     f.taken=f.done?false:g;f.line=line;f.text=t;f.dead=false;f.branches!++;f.lines!.push(line);if(g===true)f.done=true;}
    continue;
   }
   if(t==="then")continue;
   if(t==="else"){const f=stack.at(-1);if(f?.kind!=="if")throw {line,reason:"script-flow-not-modeled"};f.taken=f.done?false:f.taken===null?null:!f.taken;f.dead=false;f.branches!++;f.hasElse=true;continue;}
   if(t==="fi"){
    const f=stack.pop();if(f?.kind!=="if")throw {line,reason:"script-flow-not-modeled"};
    // When every branch of an unknown if exits, nothing after it runs on this path.
    if(f.hasElse&&f.exits===f.branches&&f.taken!==false){
     for(let i=preconditions.length-1;i>=0;i--)if(f.lines!.includes(preconditions[i].line))preconditions.splice(i,1);
     if(!exitHere())return {derivation:finish()};
    }
    continue;}
   if((m=/^while\s+(\[\[[\s\S]*?\]\])\s*;\s*do$/.exec(t))){
    if(!/\$#/.test(m[1]))throw {line,reason:"script-flow-not-modeled"};
    stack.push({kind:"while",line,text:t,taken:args.length?true:false});continue;}
   if(t==="done"){if(stack.pop()?.kind!=="while")throw {line,reason:"script-flow-not-modeled"};continue;}
   if((m=/^case\s+"?\$1"?\s+in$/.exec(t))){if(stack.at(-1)?.kind!=="while")throw {line,reason:"script-flow-not-modeled"};stack.push({kind:"case",line,text:t,taken:true});continue;}
   if(t==="esac"){if(stack.at(-1)?.kind==="arm")stack.pop();if(stack.pop()?.kind!=="case")throw {line,reason:"script-flow-not-modeled"};continue;}
   // An argument-loop arm runs only when the invocation passes its flag; its value is the next argument.
   if((m=/^([^\s)]+)\)\s*([\s\S]*?)$/.exec(t))&&stack.at(-1)?.kind!=="if"&&(stack.at(-1)?.kind==="case"||stack.at(-1)?.kind==="arm")){
    if(stack.at(-1)?.kind==="arm")stack.pop();
    const pat=m[1];const at=args.indexOf(pat);
    const taken=pat==="*"?(args.some(a=>!/^-/.test(a))?null:false):at>=0;
    stack.push({kind:"arm",line,text:t,taken});
    const body=m[2].replace(/;;\s*$/,"");
    if(taken)for(const part of split(body,/^;/)){
     const a=/^([A-Za-z_]\w*)=("?\$2"?)$/.exec(part);
     if(a){if(at+1<args.length)assign(a[1],JSON.stringify(args[at+1]),line,true);else throw {line,reason:"script-flow-not-modeled"};continue;}
     if(!statement(part,line))return {derivation:finish()};
    }
    if(/;;\s*$/.test(t))stack.pop();
    continue;
   }
   if(t===";;"){if(stack.at(-1)?.kind==="arm")stack.pop();continue;}
   if(/^(?:if|elif|case|while|until|for|select|do|\{|\})\b|^\{|^\}/.test(t))throw {line,reason:"script-flow-not-modeled"};
   if(!statement(t,line))return {derivation:finish()};
  }
  if(stack.length)return {problem:{line:stack.at(-1)!.line,reason:"script-flow-not-modeled"}};
 }catch(e:any){if(e&&typeof e.line==="number")return {problem:{line:e.line,reason:e.reason}};throw e;}
 return {derivation:finish()};

 function finish():Derivation{
  const sources=new Map<string,Source>();
  const toStdout=new Map<string,number[]>();
  for(const o of out){
   for(const [k,s] of o.val.sources)sources.set(k,s);
   for(const [e,l] of o.val.envs){
    // A credential that reaches stdout stays in the graph as a credential source (name only).
    if(credentials.has(e)){sources.set(`cred@${e}`,{kind:"credential",line:l,detail:e});toStdout.set(e,[...(toStdout.get(e)??[]),o.line]);}
    else sources.set(`env@${e}`,{kind:"environment",line:l,detail:e});
   }
  }
  const unresolvedToStdout=new Map<number,number[]>();
  for(const o of out)unresolvedCreds.forEach((c,i)=>{
   if(![...(o.val.vars?.keys()??[])].some(x=>c.vars.has(x)))return;
   sources.set(`cred-unresolved@${c.line}`,{kind:"credential",line:c.line,detail:c.name,provenance:"unresolved"});
   unresolvedToStdout.set(i,[...(unresolvedToStdout.get(i)??[]),o.line]);
  });
  // A literal echoed together with an unresolved credential is that credential, not an ordinary literal.
  for(const [k,s] of sources)if(s.kind==="literal"&&!s.branch&&[...unresolvedToStdout.values()].flat().includes(s.line))sources.delete(k);
  const unresolvedFlows:CredentialFlow[]=unresolvedCreds.map((c,i)=>({name:c.name,role:"credential",source:{kind:"unresolved",line:c.line},
   sinks:[{kind:"auth-header" as const,line:c.line},...[...new Set(unresolvedToStdout.get(i)??[])].map(l=>({kind:"stdout" as const,line:l}))]}));
  const credentialFlows:CredentialFlow[]=[...credentials].sort((a,b)=>a[1]-b[1]).map(([name,line])=>({name,role:"credential",source:{kind:"environment",line},
   sinks:[...[...new Set(headerUses.get(name)??[])].map(l=>({kind:"auth-header" as const,line:l})),...[...new Set(toStdout.get(name)??[])].map(l=>({kind:"stdout" as const,line:l}))]}));
  credentialFlows.push(...unresolvedFlows);
  const list=[...sources.values()].sort((a,b)=>a.line-b.line||a.kind.localeCompare(b.kind));
  return {file,sources:list.length?list:[{kind:"literal",line:out[0]?.line??0}],
   credentials:[...credentials].map(([name,line])=>({name,line})).sort((a,b)=>a.line-b.line),credentialFlows,holds,
   fallbacks,preconditions:preconditions.filter((p,i,a)=>a.findIndex(x=>x.line===p.line)===i),
   stdoutLines:[...new Set(out.map(o=>o.line))].sort((a,b)=>a-b)};
 }
}
