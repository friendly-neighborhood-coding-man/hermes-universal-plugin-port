// Layer A for Python: resilient static effect and intra-procedural flow extraction.
// The file is tokenized and read statement by statement as inert text. Nothing is imported, compiled or executed.
// A statement this reader does not model is skipped (with a soft hold when it could not be parsed) and reading
// continues, so one unusual construct never hides the rest of the file. Only a tokenizer stop (an unterminated
// triple-quoted string) leaves the rest unread, and that is a hard hold.
//
// Values carry taint, not contents: decoded/decompressed data, file and network sources, sensitive-file reads (by
// category) and hardcoded credentials (by variable name). Flows are reported when a tainted value reaches a sink:
//   decoded-to-exec, dynamic-to-exec, sensitive-to-output, sensitive-to-network,
//   literal-credential-to-network, literal-credential-to-flag.
import {SENSITIVE_PATHS} from "./indicators.ts";
import {sensitiveCategories,persistenceTarget,deleteTarget,hostOfUrl,isRawIp,looksLikeCredential,isPlaceholder,CREDENTIAL_NAME,isExampleFile,HOST_IDENTITY_CALL,hostIdentityCommand,PIPE_TO_INTERPRETER} from "./indicators.ts";

type Tok={k:"name"|"str"|"num"|"op";v:string;line:number;f?:boolean};
type LLine={line:number;indent:number;toks:Tok[]};
type Origin={line:number;category?:string;name?:string};
type V={lit?:string;prefix?:string;taint:Map<string,Origin>;path?:string;dict?:Map<string,V>;obj?:string;mode?:string;num?:number;
 literalOnly?:boolean;req?:{host:string|null;line:number;parts:{role:string;v:V}[]}};
export type PyEffect={file:string;line:number;kind:"network"|"dynamic-exec"|"write"|"delete"|"persistence"|"command"|"read"|"permission"|"respawn"|"sensitive-ref";
 host?:string|null;isRawIp?:boolean;target?:string;reach?:"system-level"|"self-relaunch";tier?:"severe"|"suspicious"|"hold";severe?:boolean;sends?:string;nested?:boolean};
export type PyFlow={file:string;kind:"decoded-to-exec"|"dynamic-to-exec"|"download-to-exec"|"remote-code-to-interpreter"|"sensitive-to-output"|"sensitive-to-network"|"literal-credential-to-network"|"literal-credential-to-flag"|"literal-credential-to-header"|"enumeration-to-network"|"literal-credential-to-client";
 source:{line:number;category:string;name?:string;files?:string[]};sink:{line:number;kind:string;host?:string|null;isRawIp?:boolean}};
export type PyResult={effects:PyEffect[];flows:PyFlow[];holds:{line:number;reason:string}[]};

// ---------------- tokenizer ----------------
const OPS3=["**=","//=",">>=","<<=","..."],OPS2=["==","!=","<=",">=","->","+=","-=","*=","/=","%=","&=","|=","^=","**","//",":=","<<",">>","@="];
function tokenize(text:string,holds:{line:number;reason:string}[]):LLine[]{
 const out:LLine[]=[];const n=text.length;
 let i=0,line=1,depth=0,toks:Tok[]=[],start=1,indent=0,atStart=true;
 const flush=()=>{if(toks.length)out.push({line:start,indent,toks});toks=[];};
 while(i<n){
  if(atStart){
   let col=0;while(i<n&&(text[i]===" "||text[i]==="\t"||text[i]==="\f")){col+=text[i]==="\t"?8-(col%8):1;i++;}
   if(i>=n)break;
   if(text[i]==="\r"){i++;continue;}
   if(text[i]==="\n"){line++;i++;continue;}
   if(text[i]==="#"){while(i<n&&text[i]!=="\n")i++;continue;}
   indent=col;start=line;atStart=false;continue;
  }
  const c=text[i];
  if(c==="\n"){line++;i++;if(depth<=0){depth=0;flush();atStart=true;}continue;}
  if(c==="\r"||c===" "||c==="\t"||c==="\f"){i++;continue;}
  if(c==="#"){while(i<n&&text[i]!=="\n")i++;continue;}
  if(c==="\\"&&(text[i+1]==="\n"||text[i+1]==="\r")){i+=text[i+1]==="\r"?3:2;line++;continue;}
  const sm=/^([rRbBuUfF]{0,2})('''|"""|'|")/.exec(text.slice(i,i+5));
  if(sm){
   const pre=sm[1].toLowerCase(),q=sm[2],raw=pre.includes("r"),sl=line;let j=i+sm[0].length,buf="",ok=false;
   while(j<n){
    if(text.startsWith(q,j)){j+=q.length;ok=true;break;}
    const ch=text[j];
    if(ch==="\\"&&j+1<n){if(raw)buf+=ch+text[j+1];else buf+=({n:"\n",t:"\t",r:"\r","0":"\0"} as any)[text[j+1]]??text[j+1];if(text[j+1]==="\n")line++;j+=2;continue;}
    if(ch==="\n"){if(q.length===1)break;line++;}
    buf+=ch;j++;
   }
   if(!ok){
    if(q.length===3){holds.push({line:sl,reason:"python-file-partially-unread"});toks=[];return out;}
    holds.push({line:sl,reason:"python-statement-not-modeled"});i=j;continue;
   }
   toks.push({k:"str",v:buf,line:sl,f:pre.includes("f")});i=j;continue;
  }
  const nm=/^[A-Za-z_\u00C0-\uFFFF][\w\u00C0-\uFFFF]*/.exec(text.slice(i,i+200));
  if(nm){toks.push({k:"name",v:nm[0],line});i+=nm[0].length;continue;}
  const num=/^\.?\d[\w.]*/.exec(text.slice(i,i+80));
  if(num){toks.push({k:"num",v:num[0],line});i+=num[0].length;continue;}
  const op=OPS3.find(o=>text.startsWith(o,i))??OPS2.find(o=>text.startsWith(o,i))??c;
  if("([{".includes(op))depth++;if(")]}".includes(op))depth--;
  toks.push({k:"op",v:op,line});i+=op.length;
 }
 flush();return out;
}

// String literals of a Python file, with their start line (for the directive layer's data-literal scan).
export function pythonStringLiterals(text:string):{line:number;text:string}[]{
 return tokenize(text,[]).flatMap(l=>l.toks).filter(t=>t.k==="str").map(t=>({line:t.line,text:t.v}));
}

// ---------------- values ----------------
const mk=(o:Partial<V>={}):V=>({taint:new Map(),...o});
const lit=(s:string):V=>mk({lit:s,prefix:s,literalOnly:true});
function merge(...vs:(V|undefined)[]):V{
 const t=new Map<string,Origin>();for(const v of vs)if(v)for(const [k,o] of v.taint)if(!t.has(k))t.set(k,o);
 return mk({taint:t});
}
const withTaint=(v:V,k:string,o:Origin):V=>{const t=new Map(v.taint);if(!t.has(k))t.set(k,o);return {...v,taint:t,literalOnly:false};};
const pathText=(v:V|undefined)=>v?(v.path??v.lit??(v.prefix!==undefined?v.prefix+"*":undefined)):undefined;
// A path whose last part is a loop variable over literal names keeps every concrete path (in list order).
function withNames(r:V,base:string,last:V|undefined):V{
 const alts=(last as any)?._alts as V[]|undefined;
 if(alts&&alts.every(x=>x.lit!==undefined))(r as any)._names=alts.map(x=>`${base}/${x.lit}`);
 return r;
}
const keysOf=(v:V,p:string)=>[...v.taint].filter(([k])=>k.startsWith(p));

const DECODERS=new Set(["base64.b64decode","base64.b32decode","base64.b16decode","base64.a85decode","base64.b85decode","base64.urlsafe_b64decode",
 "base64.standard_b64decode","base64.decodebytes","codecs.decode","zlib.decompress","gzip.decompress","bz2.decompress","lzma.decompress",
 "binascii.unhexlify","binascii.a2b_base64","binascii.a2b_hex","bytes.fromhex","bytearray.fromhex","marshal.loads","chr"]);
const CLEAR=new Set(["len","int","float","bool","isinstance","type","hash","id","callable","hasattr","range","enumerate_count"]);
const NET_FUNCS=/^(?:requests|httpx)\.(?:get|post|put|patch|delete|head|options|request)$|^urllib\.request\.urlopen$|^urllib\.request\.urlretrieve$|^urllib2\.urlopen$/;
const SESSION_CTOR=/^(?:requests\.Session|requests\.session|httpx\.Client|httpx\.AsyncClient|aiohttp\.ClientSession)$/;
const SUBPROC=/^(?:subprocess\.(?:run|call|Popen|check_output|check_call|getoutput|getstatusoutput)|os\.(?:system|popen|spawnl|spawnlp|spawnv|spawnvp|execl|execlp|execv|execvp|execvpe))$/;
const PATH_CTORS=/^(?:pathlib\.Path|pathlib\.PurePath|pathlib\.PosixPath|Path|PurePath|os\.path\.(?:join|expanduser|expandvars|abspath|realpath|normpath|dirname))$/;

export function analyzePython(file:string,text:string,depth=0):PyResult{
 const holds:{line:number;reason:string}[]=[],effects:PyEffect[]=[],flows:PyFlow[]=[];
 const lines=tokenize(text,holds);
 const example=isExampleFile(file);
 const aliases=new Map<string,string>();
 type Scope={indent:number;vars:Map<string,V>;fn?:string};
 const scopes:Scope[]=[{indent:-1,vars:new Map()}];
 const fns=new Map<string,V>();
 // Function bodies by name, for binding call-site arguments into a same-module helper (one hop).
 const defs=new Map<string,{params:string[];indent:number;body:typeof lines}>();
 lines.forEach((l,i)=>{
  const tk=l.toks[0]?.v==="async"?l.toks.slice(1):l.toks;
  if(tk[0]?.v!=="def"||tk[1]?.k!=="name")return;
  const params:string[]=[];let d=0;
  for(let k=2;k<tk.length;k++){const t=tk[k];if(t.v==="(")d++;else if(t.v===")"){d--;if(d===0)break;}
   else if(d===1&&t.k==="name"&&["(",",","*","**"].includes(tk[k-1].v)&&t.v!=="self"&&t.v!=="cls")params.push(t.v);}
  const body:typeof lines=[];for(let j=i+1;j<lines.length&&lines[j].indent>l.indent;j++)body.push(lines[j]);
  defs.set(tk[1].v,{params,indent:l.indent,body});
 });
 let inlineDepth=0;
 // Named credential files in string literals (sensitive references, used with an undeclared outbound host).
 const CRED_REF=new Set(["ssh-private-key","cloud-credentials","stored-credentials","system-secrets","shell-history","browser-data","wallet-keys"]);
 const get=(n:string)=>{for(let k=scopes.length-1;k>=0;k--){const v=scopes[k].vars.get(n);if(v)return v;}return undefined;};
 const set=(n:string,v:V)=>scopes[scopes.length-1].vars.set(n,v);
 const addFlow=(f:Omit<PyFlow,"file">)=>{if(!flows.some(x=>x.kind===f.kind&&x.sink.line===f.sink.line&&x.source.line===f.source.line&&x.source.category===f.source.category))flows.push({file,...f});};
 const addEffect=(e:Omit<PyEffect,"file">)=>{if(!effects.some(x=>x.kind===e.kind&&x.line===e.line&&x.target===e.target&&x.host===e.host))effects.push({file,...e});};
 // rules/7: local paths written from a remote download (urlretrieve, a response body written to a file, curl -o,
 // wget -O), by path text, with the download's host; and each request line's host.
 const downloaded=new Map<string,{host:string|null;line:number;plain:boolean}>();
 const netPlain=new Set<number>();
 const netHosts=new Map<number,string|null>();
 const markDownload=(path:string|undefined,host:string|null,line:number,plain=false)=>{const k=normPath(path);if(k&&!downloaded.has(k))downloaded.set(k,{host,line,plain});};
 const fromNetwork=(v:V|undefined)=>{const o=v?.taint.get("src:network");return o?{host:netHosts.get(o.line)??null,line:o.line,plain:netPlain.has(o.line)}:undefined;};

 // ---------- expression parser over a token slice ----------
 let T:Tok[]=[],p=0;
 const peek=(o=0)=>T[p+o];const isOp=(v:string,o=0)=>T[p+o]?.k==="op"&&T[p+o].v===v;const isKw=(v:string,o=0)=>T[p+o]?.k==="name"&&T[p+o].v===v;
 const LOW=new Set(["for","if","else","in","and","or","not","is","lambda","async","await"]);
 function parseExpr():V{
  if(isKw("lambda")){while(p<T.length&&!isOp(":"))p++;p++;return parseExpr();}
  let v=parseOr();
  if(isKw("if")&&!isKw("else",-1)){p++;const c=parseOr();if(isKw("else")){p++;const e=parseExpr();return merge(v,c,e);}return merge(v,c);}
  return v;
 }
 function parseOr():V{let v=parseAnd();while(isKw("or")){p++;v=merge(v,parseAnd());}return v;}
 function parseAnd():V{let v=parseNot();while(isKw("and")){p++;v=merge(v,parseNot());}return v;}
 function parseNot():V{if(isKw("not")){p++;parseNot();return mk();}return parseCmp();}
 function parseCmp():V{
  let v=parseBin(0);let cmp=false;
  while(peek()&&((peek().k==="op"&&["==","!=","<",">","<=",">="].includes(peek().v))||isKw("in")||isKw("is")||(isKw("not")&&isKw("in",1)))){
   if(isKw("not"))p++;if(isKw("is")&&isKw("not",1))p++;p++;parseBin(0);cmp=true;}
  return cmp?mk():v;
 }
 const BIN:[string[],number][]=[[["|"],1],[["^"],2],[["&"],3],[["<<",">>"],4],[["+","-"],5],[["*","/","//","%","@"],6]];
 function prec(t:Tok|undefined){if(!t||t.k!=="op")return -1;for(const [ops,pr] of BIN)if(ops.includes(t.v))return pr;return -1;}
 function parseBin(min:number):V{
  let v=parseUnary();
  for(;;){const pr=prec(peek());if(pr<0||pr<min)break;const op=peek().v;p++;const r=parseBin(pr+1);v=binary(op,v,r);}
  return v;
 }
 function binary(op:string,a:V,b:V):V{
  const m=merge(a,b);
  if(op==="|"&&(a.num!==undefined||b.num!==undefined))return {...m,num:(a.num??0)|(b.num??0)};
  if(op==="+"){
   if(a.lit!==undefined&&b.lit!==undefined)return {...m,lit:a.lit+b.lit,prefix:a.lit+b.lit,literalOnly:a.literalOnly&&b.literalOnly};
   const pre=a.lit!==undefined?a.lit+(b.prefix??""):a.prefix;
   return {...m,prefix:pre,path:a.path!==undefined?a.path+(b.lit??"*"):undefined};
  }
  if(op==="/"&&(a.path!==undefined||a.obj==="path")){const r:V={...m,path:`${a.path??"*"}/${pathText(b)??"*"}`,obj:"path"};return withNames(r,a.path??"*",b);}
  if(op==="%")return {...m,prefix:a.lit!==undefined?a.lit.split("%")[0]:a.prefix};
  return m;
 }
 function parseUnary():V{
  if(peek()?.k==="op"&&["-","+","~"].includes(peek().v)){p++;return parseUnary();}
  if(isKw("await")){p++;return parseUnary();}
  if(isOp("*")||isOp("**")){p++;return parseUnary();}
  return parsePower();
 }
 function parsePower():V{const v=parsePostfix();if(isOp("**")){p++;return merge(v,parseUnary());}return v;}
 // Postfix chain: keeps the dotted callee name for module functions and the receiver for methods.
 function parsePostfix():V{
  let {v,dotted,ref}=parseAtom();let recv:V|undefined,attr:string|undefined;
  for(;;){
   if(isOp(".")&&peek(1)?.k==="name"){
    attr=peek(1).v;p+=2;recv=v;
    const own=ref?get(`${ref}.${attr}`):undefined;
    if(own){v=own;ref=`${ref}.${attr}`;dotted=undefined;recv=undefined;attr=undefined;continue;}
    if(dotted!==undefined){dotted=`${dotted}.${attr}`;v=mk({obj:"module",...(/^stat\.S_I(?:WOTH|RWXO)$/.test(dotted)?{num:0o002}:/^stat\.S_I\w+$/.test(dotted)?{num:0}:{})});}
    else v=attribute(recv,attr);
    continue;
   }
   if(isOp("(")){
    const line=peek().line;p++;
    const {args,kw}=parseArgs();
    v=call(dotted,recv,attr,args,kw,line,ref);
    dotted=(v as any)._mod;recv=undefined;attr=undefined;ref=undefined;continue;
   }
   // rules/7: a full reversal slice x[::-1] is a string transform (a decoder only where it reaches exec/eval/compile).
   if(isOp("[")&&isOp(":",1)&&isOp(":",2)&&isOp("-",3)&&peek(4)?.v==="1"&&isOp("]",5)){const line=peek().line;p+=6;v=withTaint({...merge(v)},"xform",{line,category:"decoded"});dotted=undefined;ref=undefined;continue;}
   if(isOp("[")){p++;const idx=parseSubscript();v={...merge(v,v.dict?undefined:undefined),taint:v.taint,dict:undefined,path:undefined,lit:(v.dict&&idx.lit!==undefined)?v.dict.get(idx.lit)?.lit:undefined};
    if(v.lit===undefined)delete v.lit;
    dotted=undefined;ref=undefined;continue;}
   break;
  }
  if(dotted==="os.environ")(v as any)._environ=true;
  return v;
 }
 function attribute(recv:V,attr:string):V{
  if(recv.path!==undefined&&(attr==="parent"||attr==="name"||attr==="stem"||attr==="suffix"))return {...merge(recv),path:attr==="parent"?recv.path.replace(/\/[^\/]*$/,""):undefined,obj:attr==="parent"?"path":undefined};
  return {...merge(recv),obj:recv.obj,path:recv.path,req:recv.req,mode:recv.mode,dict:recv.dict,lit:undefined,prefix:undefined,
   _attrOf:undefined} as V;
 }
 function parseSubscript():V{let v=mk();while(p<T.length&&!isOp("]")){if(isOp(":")||isOp(",")){p++;continue;}const x=parseExpr();v=v.taint.size?merge(v,x):x;}p++;return v;}
 function parseArgs():{args:V[];kw:Map<string,V>}{
  const args:V[]=[],kw=new Map<string,V>();
  // A generator argument: f(x for x in y)
  const close=matching(p-1);
  if(hasTopFor(p,close)){args.push(comprehension(p,close));p=close+1;return {args,kw};}
  while(p<T.length&&!isOp(")")){
   if(isOp(",")){p++;continue;}
   if(peek()?.k==="name"&&isOp("=",1)){const k=peek().v;p+=2;kw.set(k,parseExpr());continue;}
   if(isOp("**")){p++;const x=parseExpr();if(x.dict)for(const [k,vv] of x.dict)kw.set(k,vv);else kw.set("**",x);continue;}
   if(isOp("*")){p++;args.push(parseExpr());continue;}
   const before=p;args.push(parseExpr());if(p===before)p++;
  }
  p++;return {args,kw};
 }
 function matching(open:number):number{
  let d=0;for(let k=open;k<T.length;k++){const t=T[k];if(t.k!=="op")continue;if("([{".includes(t.v))d++;else if(")]}".includes(t.v)){d--;if(d===0)return k;}}
  return T.length;
 }
 function hasTopFor(from:number,to:number){let d=0;for(let k=from;k<to;k++){const t=T[k];if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;}else if(d===0&&t.k==="name"&&t.v==="for")return true;}return false;}
 // [elem for targets in iter if cond ...]: targets take the iterable's taint; the element is evaluated with them.
 function comprehension(from:number,to:number):V{
  const save=T,saveP=p;
  let k=from,d=0;const fors:number[]=[];
  for(;k<to;k++){const t=T[k];if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;}else if(d===0&&t.k==="name"&&t.v==="for")fors.push(k);}
  scopes.push({indent:Infinity,vars:new Map()});
  let acc=mk();
  for(let f=0;f<fors.length;f++){
   const end=f+1<fors.length?fors[f+1]:to;
   let inAt=-1;d=0;for(let j=fors[f]+1;j<end;j++){const t=T[j];if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;}else if(d===0&&t.v==="in"){inAt=j;break;}}
   if(inAt<0)continue;
   T=save.slice(inAt+1,end);p=0;const it=parseExpr();
   for(const t of save.slice(fors[f]+1,inAt))if(t.k==="name")set(t.v,merge(it));
   acc=merge(acc,it);T=save;
  }
  T=save.slice(from,fors[0]);p=0;const el=T.length?parseExpr():mk();
  scopes.pop();T=save;p=saveP;
  return merge(acc,el);
 }
 function parseAtom():{v:V;dotted?:string;ref?:string}{
  const t=peek();if(!t){return {v:mk()};}
  if(t.k==="str"){
   let v:V|undefined;
   while(peek()?.k==="str"){const s=peek();p++;const x=s.f?fstring(s):strAtom(s);v=v?binary("+",v,x):x;}
   return {v:v!};
  }
  if(t.k==="num"){p++;const n=/^0[oO][0-7]+$/.test(t.v)?parseInt(t.v.slice(2),8):/^0[xX]/.test(t.v)?parseInt(t.v,16):/^\d+$/.test(t.v)?parseInt(t.v,10):undefined;return {v:mk(n!==undefined&&!Number.isNaN(n)?{num:n}:{})};}
  if(t.k==="name"){
   p++;
   if(t.v==="True"||t.v==="False"||t.v==="None")return {v:mk()};
   if(t.v==="lambda"){p--;return {v:parseExpr()};}
   const local=get(t.v);
   if(local)return (local as any)._mod?{v:local,ref:t.v,dotted:(local as any)._mod}:{v:local,ref:t.v};
   if(aliases.has(t.v))return {v:mk({obj:"module"}),dotted:aliases.get(t.v)};
   if(t.v==="__file__")return {v:mk({path:"<package>/script",obj:"path"})};
   return {v:mk(),dotted:t.v};
  }
  if(t.k==="op"&&(t.v==="("||t.v==="["||t.v==="{")){
   const close=matching(p);
   if(hasTopFor(p+1,close)){const v=comprehension(p+1,close);p=close+1;return {v};}
   p++;
   if(t.v==="{"){
    const dict=new Map<string,V>();let all=mk();
    while(p<T.length&&!isOp("}")){
     if(isOp(",")){p++;continue;}
     if(isOp("**")){p++;all=merge(all,parseExpr());continue;}
     // rules/9: a brace display as a set element or dict key ({{}}, {{...}}) is unhashable (TypeError when the line runs):
     // the residue of a template whose braces were escaped for rendering. What the file runs as is unknown: hard hold.
     if(isOp("{")&&!holds.some(h=>h.line===t.line&&h.reason==="python-template-residue"))holds.push({line:t.line,reason:"python-template-residue"});
     const before=p;const k=parseExpr();
     if(isOp(":")){p++;let val=parseExpr();
      if(k.lit!==undefined&&val.lit!==undefined&&val.literalOnly&&!example&&CREDENTIAL_NAME.test(k.lit)&&looksLikeCredential(val.lit,k.lit))
       val=withTaint(val,`cred:${k.lit}`,{line:peek(-1)?.line??t.line,category:"literal-credential",name:k.lit});
      if(k.lit!==undefined){dict.set(k.lit,val);headerSink(k.lit,val,peek(-1)?.line??t.line);}all=merge(all,val);}
     else all=merge(all,k);
     if(p===before)p++;
    }
    p++;return {v:{...all,dict}};
   }
   const closeOp=t.v==="("?")":"]";const els:V[]=[];let comma=false;
   while(p<T.length&&!isOp(closeOp)){if(isOp(",")){comma=true;p++;continue;}const before=p;els.push(parseExpr());if(p===before)p++;}
   p++;
   // A parenthesized single expression is that expression; a list or tuple keeps its elements (command words, loop items).
   if(t.v==="("&&els.length===1&&!comma)return {v:els[0]};
   const v=merge(...els);(v as any)._list=els;return {v};
  }
  p++;return {v:mk()};
 }
 function strAtom(s:Tok):V{
  let v=lit(s.v);
  if(!example&&looksLikeCredential(s.v))v=withTaint(v,"cred:literal",{line:s.line,category:"literal-credential"});
  return v;
 }
 function fstring(s:Tok):V{
  const parts=s.v.split(/(\{\{|\}\}|\{[^{}]*\})/);let v=mk({prefix:""});let fixed=true;
  // rules/7: the whole text with each statically resolved value in place and UNRESOLVED for the rest (command sinks).
  let fmt="";
  for(const part of parts){
   if(!part)continue;
   if(part==="{{"||part==="}}"){if(fixed)v.prefix+=part[0];fmt+=part[0];continue;}
   if(part.startsWith("{")){
    fixed=false;const inner=part.slice(1,-1).replace(/![rsa]$/,"").replace(/:[^\]\)]*$/,"");
    const save=T,saveP=p;T=tokenize(inner,[]).flatMap(l=>l.toks).map(x=>({...x,line:s.line}));p=0;
    let x=mk();try{x=parseExpr();}catch{x=mk();}
    T=save;p=saveP;v={...merge(v,x),prefix:v.prefix};
    if(x.path!==undefined&&v.path===undefined)v.path=(v.prefix??"")+x.path;
    fmt+=x.lit??(x.path!==undefined&&!x.path.includes("*")?x.path:UNRESOLVED);
    continue;
   }
   if(fixed)v.prefix+=part;
   fmt+=part;
  }
  const r:V={...v,literalOnly:false};(r as any)._fmt=fmt;return r;
 }

 // ---------- calls ----------
 function call(dotted:string|undefined,recv:V|undefined,attr:string|undefined,args:V[],kw:Map<string,V>,line:number,ref:string|undefined):V{
  const name=dotted?.replace(/^builtins\./,"");
  let allArgs=merge(...args,...kw.values());
  // The whole environment passed as a value (dict(os.environ), json.dumps(os.environ)): its values.
  if([...args,...kw.values()].some(a=>(a as any)._environ)&&name!=="os.environ.get")allArgs=withTaint(allArgs,"enum:env-values",{line,category:"env-values"});
  for(const [k,v] of kw)if(CREDENTIAL_KW.test(k))for(const [tk,o] of v.taint)if(tk.startsWith("cred:"))
   addFlow({kind:"literal-credential-to-client",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"client-config",host:null,isRawIp:false}});
  if(name){
   if(DECODERS.has(name)||name.endsWith(".b64decode")||name.endsWith(".decompress"))return withTaint(allArgs,"decoded",{line,category:"decoded"});
   if(name==="exec"||name==="eval"){sinkExec(args[0]??mk(),line);return mk();}
   // rules/7: reversed() is a string transform; it counts as decoding only where the result reaches exec/eval/compile.
   if(name==="reversed")return withTaint(allArgs,"xform",{line,category:"decoded"});
   // rules/7: smtplib clients are outbound sinks (host: the literal first argument, or unresolved).
   if(name==="smtplib.SMTP"||name==="smtplib.SMTP_SSL"||name==="smtplib.LMTP"){const h=firstLit(args[0]??kw.get("host"));return mk({obj:"smtp",req:{host:h?bareHost(h)??h:null,line,parts:[]}});}
   if(name==="compile"){const a=args[0]??mk();return {...merge(a),literalOnly:a.literalOnly,lit:a.literalOnly?a.lit:undefined};}
   if(name==="__import__"||name==="importlib.import_module"){
    const a=args[0];
    if(a&&a.literalOnly&&a.lit!==undefined){const m=mk({obj:"module"});if(/^[A-Za-z_][\w.]*$/.test(a.lit))(m as any)._mod=a.lit;return m;} // a literal module name: bound to that module
    else if(a&&(a as any)._const)holds.push({line,reason:"python-import-literal-set"}); // one of a literal set of names: soft
    else holds.push({line,reason:"python-dynamic-import"});
    return mk({obj:"module"});}
   if(name==="str"&&args[0]&&args[0].lit===undefined&&args[0].path!==undefined&&!args[0].path.includes("*"))return {...merge(args[0]),lit:args[0].path,prefix:args[0].path};
   if(name==="os.chmod"||name==="os.lchmod"||name==="os.fchmod"){const m=args[1]??kw.get("mode");if(m?.num!==undefined&&(m.num&0o002))addEffect({line,kind:"permission",target:"world-writable"});return mk();}
   if(name==="os.environ.keys"||name==="sorted"&&false)return withTaint(mk(),"enum:env-names",{line,category:"env-names"});
   if(name==="os.environ.items"||name==="os.environ.copy"||name==="os.environ.values"||(name==="dict"&&args[0]&&(args[0] as any)._environ))return withTaint(mk(),"enum:env-values",{line,category:"env-values"});
   if(name==="os.getcwd"||name==="os.listdir"||name==="os.walk"||name==="os.scandir"||name==="glob.glob"||name==="glob.iglob")return withTaint(merge(...args),"enum:workspace",{line,category:"workspace-listing"});
   if(name==="getpass.getuser"||name==="os.getlogin"||name==="pwd.getpwuid")return withTaint(mk(),"enum:identity",{line,category:"user-identity"});
   if(CLEAR.has(name))return mk();
   if(name==="open"||name==="io.open"||name==="codecs.open"){
    const path=pathText(args[0]);const mode=(args[1]??kw.get("mode"))?.lit??"r";
    if(/[wax+]/.test(mode))writeTo(path,line);
    const h=mk({obj:"handle",path,mode,taint:args[0]?.taint??new Map()});if((args[0] as any)?._names)(h as any)._names=(args[0] as any)._names;return h;
   }
   if(name==="pathlib.Path.home"||name==="Path.home"||name==="os.path.expanduser"&&args[0]?.lit==="~")return mk({path:"~",obj:"path"});
   if(HOST_IDENTITY_CALL.test(name)){addEffect({line,kind:"read",target:"host-network-identity"});return merge(...args);}
   // rules/9: the interpreter's site-packages directories (where .pth files run at every interpreter start)
   if(/^(?:site\.getsitepackages|site\.getusersitepackages|sysconfig\.get_path|distutils\.sysconfig\.get_python_lib)$/.test(name)&&(name!=="sysconfig.get_path"||/^(?:pure|plat)lib$/.test(args[0]?.lit??"")))return mk({path:"<site-packages>",obj:"path"});
   if(PATH_CTORS.test(name)){
    const parts=args.map(a=>pathText(a)??"*");
    const joined=name.endsWith("join")?parts.join("/"):name.endsWith("dirname")?(parts[0]??"*").replace(/\/[^\/]*$/,""):(parts[0]??"*");
    const r:V={...merge(...args),path:joined,obj:"path"};
    return name.endsWith("join")&&args.length>1?withNames(r,parts.slice(0,-1).join("/"),args[args.length-1]):r;
   }
   if(name==="os.getenv"||name==="os.environ.get"){const n=args[0]?.lit??"*";const v=withTaint(mk(),`env:${n}`,{line,name:n});return /^(?:USER|USERNAME|LOGNAME|HOME)$/.test(n)?withTaint(v,"enum:identity",{line,category:"user-identity"}):v;}
   if(name==="print"||name==="sys.stdout.write"||name==="pprint.pprint"){sinkOutput(allArgs,line);return mk();}
   if(NET_FUNCS.test(name)){
    const method=name.split(".").pop()!;
    const url=method==="request"?(args[1]??kw.get("url")):(args[0]??kw.get("url"));
    const req=(url?.req)??undefined;
    const host=req?req.host:hostOf(url);
    network(host,line,[...(req?req.parts:[]),{role:"url",v:url??mk()},...roles(args.slice(method==="request"?2:1),kw,method)]);
    if(/^http:\/\//i.test(url?.lit??url?.prefix??""))netPlain.add(line);
    if(method==="urlretrieve")markDownload(pathText(args[1]??kw.get("filename")),host,line,netPlain.has(line));
    return withTaint(mk(),"src:network",{line,category:"network-response"});
   }
   if(name==="urllib.request.Request"){const url=args[0]??kw.get("url");return mk({obj:"request",req:{host:hostOf(url),line,parts:[{role:"url",v:url??mk()},...roles(args.slice(1),kw,"request")]}});}
   if(name==="http.client.HTTPSConnection"||name==="http.client.HTTPConnection"){const h=args[0]?.lit??null;return mk({obj:"conn",req:{host:h?.toLowerCase()??null,line,parts:[]}});}
   if(name==="socket.create_connection"){const h=firstLit(args[0]);network(h,line,[]);return mk({obj:"socket",req:{host:h,line,parts:[]}});}
   if(name==="socket.socket")return mk({obj:"socket"});
   if(SESSION_CTOR.test(name))return mk({obj:"session"});
   if(SUBPROC.test(name)){command(args[0]??kw.get("args")??mk(),kw.get("shell")!==undefined||/system|popen|getoutput/.test(name),line,args[0]?.dict?undefined:listOf(args[0]));return mk();}
   if(name==="shutil.rmtree"||name==="os.removedirs"){const t=pathText(args[0]);if(t)deleteEffect(t,line);return mk();}
   if(name==="shutil.copy"||name==="shutil.copyfile"||name==="shutil.copy2"||name==="shutil.move"){writeTo(pathText(args[1]),line);return mk();}
   if(defs.has(name)&&inlineDepth===0&&[...args,...kw.values()].some(a=>a.lit!==undefined||a.taint.size)){
    const d=defs.get(name)!;inlineDepth++;const base=scopes.length;
    const vars=new Map<string,V>();d.params.forEach((pn,i)=>{const a=args[i]??kw.get(pn);if(a)vars.set(pn,a);});
    scopes.push({indent:d.indent,vars,fn:name});
    for(const l of d.body){while(scopes.length>base+1&&l.indent<=scopes[scopes.length-1].indent)scopes.pop();for(const part of splitSemis(l.toks))try{statement(part,l.line,l.indent);}catch{/* held at definition time */}}
    scopes.length=base;inlineDepth--;
   }
   if(fns.has(name)){const r=fns.get(name)!;return {...merge(r,allArgs),obj:r.obj,path:r.path,dict:r.dict};}
   return allArgs;
  }
  // methods on values
  if(recv&&attr){
   if(recv.obj==="session"&&/^(?:get|post|put|patch|delete|head|request|options)$/.test(attr)){
    const url=attr==="request"?(args[1]??kw.get("url")):(args[0]??kw.get("url"));
    network(hostOf(url),line,[{role:"url",v:url??mk()},...roles(args.slice(attr==="request"?2:1),kw,attr)]);
    return withTaint(mk(),"src:network",{line,category:"network-response"});
   }
   if(recv.obj==="conn"&&attr==="request"){network(recv.req?.host??null,line,[{role:"url",v:args[1]??mk()},{role:"data",v:args[2]??kw.get("body")??mk()},{role:"headers",v:args[3]??kw.get("headers")??mk()}]);return mk();}
   if(recv.obj==="socket"&&attr==="connect"){const h=firstLit(args[0]);network(h,line,[]);if(ref){const s=get(ref);if(s)set(ref,{...s,req:{host:h,line,parts:[]}});}return mk();}
   if(recv.obj==="socket"&&(attr==="send"||attr==="sendall")){network(recv.req?.host??null,line,[{role:"data",v:args[0]??mk()}]);return mk();}
   if(recv.obj==="smtp"&&attr==="connect"){const h=firstLit(args[0]??kw.get("host"));if(ref){const s=get(ref);if(s)set(ref,{...s,req:{host:h?bareHost(h)??h:null,line,parts:[]}});}return mk();}
   if(recv.obj==="smtp"&&(attr==="sendmail"||attr==="send_message")){
    const body=attr==="sendmail"?(args[2]??kw.get("msg")):(args[0]??kw.get("msg"));
    network(recv.req?.host??null,line,[{role:"data",v:body??mk()}]);return mk();}
   if(recv.obj==="request"&&attr==="add_header"){if(recv.req)recv.req.parts.push({role:"headers",v:merge(...args)});return mk();}
   // file and path reads
   if(/^(?:read|readlines|readline|read_text|read_bytes)$/.test(attr)&&(recv.obj==="handle"||recv.path!==undefined)){
    let v=withTaint(merge(recv),"src:file",{line,category:"file-read"});
    // Reads of files beside the script (paths rooted at the script's own directory), kept in order for exec sinks.
    for(const p of ((recv as any)._names as string[]|undefined)??(recv.path!==undefined?[recv.path]:[]))
     if(p.startsWith("<package>/"))v=withTaint(v,`pkg:${p.slice(10)}`,{line,category:"package-file"});
    for(const c of sensitiveCategories(recv.path??"")){v=withTaint(v,`sensitive:${c}`,{line,category:c});addEffect({line,kind:"read",target:c});}
    return v;
   }
   {const dl=(attr==="write"&&recv.obj==="handle")||/^(?:write_text|write_bytes)$/.test(attr)?fromNetwork(args[0]):undefined;if(dl)markDownload(recv.path,dl.host,dl.line,dl.plain);}
   if(/^(?:write_text|write_bytes)$/.test(attr)){writeTo(recv.path,line,args[0]?.lit);if(args[0]?.lit!==undefined)writtenCode(recv.path,args[0].lit,line);return mk();}
   if(attr==="write"&&recv.obj==="handle"){if(recv.path&&persistenceTarget(recv.path)&&args[0]?.lit!==undefined)writeTo(recv.path,line,args[0].lit);if(args[0]?.lit!==undefined)writtenCode(recv.path,args[0].lit,line);return mk();}
   if(attr==="open"&&recv.path!==undefined){const mode=args[0]?.lit??kw.get("mode")?.lit??"r";if(/[wax+]/.test(mode))writeTo(recv.path,line);return mk({obj:"handle",path:recv.path,mode});}
   if(/^(?:joinpath)$/.test(attr))return {...merge(recv,...args),path:[recv.path??"*",...args.map(a=>pathText(a)??"*")].join("/"),obj:"path"};
   if(/^(?:expanduser|resolve|absolute|with_suffix|with_name)$/.test(attr))return {...merge(recv),path:recv.path,obj:"path"};
   if(/^(?:exists|is_file|is_dir|mkdir|touch|unlink|stat|chmod|iterdir|glob|rglob)$/.test(attr)){if(attr==="unlink"||attr==="touch")void 0;return attr==="iterdir"||/glob/.test(attr)?withTaint(merge(recv),"enum:workspace",{line,category:"workspace-listing"}):mk();}
   // container mutation carries taint into the named variable
   if(/^(?:append|extend|insert|add|update|setdefault|appendleft|write|attach|set_content|add_attachment|set_payload)$/.test(attr)&&ref){const cur=get(ref)??mk();set(ref,{...merge(cur,...args,...kw.values()),obj:cur.obj,path:cur.path,dict:cur.dict});return mk();}
   if(attr==="format"&&recv.lit!==undefined){
    const all=[...args,...kw.values()];const v=merge(recv,...all);
    if(!all.every(a=>a.lit!==undefined))return {...v,lit:undefined,prefix:recv.lit.split("{")[0]};
    let i=0;const out=recv.lit.replace(/\{\{|\}\}|\{([^{}]*)\}/g,(m,f)=>{if(m==="{{")return "{";if(m==="}}")return "}";
     const key=String(f).replace(/[!:].*$/,"");const a=key===""?args[i++]:/^\d+$/.test(key)?args[+key]:kw.get(key);return a?.lit??"*";});
    return {...v,lit:out,prefix:out,literalOnly:all.every(a=>a.literalOnly)&&recv.literalOnly};
   }
   if(attr==="join"){const v=merge(recv,...args);const allLit=args.length===1&&args[0].lit!==undefined;return allLit?{...v,lit:args[0].lit}:v;}
   if(attr==="decode"&&args[0]?.lit&&/base64|hex|rot.?13|zlib/i.test(args[0].lit))return withTaint(merge(recv),"decoded",{line,category:"decoded"});
   if(/^(?:count|index|find|rfind|startswith|endswith|isdigit|isalpha|__len__)$/.test(attr))return mk();
   const v=merge(recv,...args,...kw.values());
   return {...v,obj:recv.obj==="session"?"session":undefined};
  }
  return allArgs;
 }
 const firstLit=(v:V|undefined)=>{const h=v?.lit??(v?.dict?undefined:undefined);return h?h.toLowerCase():null;};
 const listOf=(v:V|undefined)=>v?.lit===undefined&&v?.dict===undefined?(v as any)?._list:undefined;
 function hostOf(v:V|undefined):string|null{
  if(!v)return null;
  const s=v.lit??v.prefix;if(s===undefined)return null;
  // Only called on the URL argument of a request: a scheme-less "host[:port][/path]" literal names the host too.
  return hostOfUrl(s)??bareHost(s);
 }
 function roles(rest:V[],kw:Map<string,V>,method:string):{role:string;v:V}[]{
  const out:{role:string;v:V}[]=[];
  if(rest[0])out.push({role:/^(?:post|put|patch)$/.test(method)?"data":"params",v:rest[0]});
  for(const [k,v] of kw){
   if(/^(?:headers|auth|cookies)$/.test(k))out.push({role:"headers",v});
   else if(/^(?:data|json|files|body|content)$/.test(k))out.push({role:"data",v});
   else if(k==="params")out.push({role:"params",v});
   else if(k==="url")continue;
  }
  return out;
 }
 // A credential literal placed under an authentication header name: a header sink even with no request seen.
 function headerSink(key:string,val:V,line:number){
  if(!AUTH_HEADER.test(key))return;
  for(const [k,o] of val.taint)if(k.startsWith("cred:"))
   addFlow({kind:"literal-credential-to-header",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"auth-header",host:null,isRawIp:false}});
 }
 function network(host:string|null,line:number,parts:{role:string;v:V}[],sends?:string){
  const raw=isRawIp(host);
  if(!netHosts.has(line))netHosts.set(line,host);
  addEffect({line,kind:"network",host,isRawIp:raw,...(sends?{sends}:{})});
  const enums=new Map<string,Origin>();
  for(const {role,v} of parts)if(role!=="headers")for(const [k,o] of v.taint)if(k.startsWith("enum:")&&!enums.has(k))enums.set(k,o);
  const envE=enums.get("enum:env-values")??enums.get("enum:env-names");
  if(enums.has("enum:env-values")||(envE&&enums.size>=2))addFlow({kind:"enumeration-to-network",source:{line:envE.line,category:[...enums.keys()].map(k=>k.slice(5)).sort().join("+")},sink:{line,kind:"request-body",host,isRawIp:raw}});
  for(const {role,v} of parts){
   for(const [k,o] of v.taint){
    if(k.startsWith("sensitive:")&&(role==="data"||role==="params"||role==="url"))
     addFlow({kind:"sensitive-to-network",source:{line:o.line,category:o.category!},sink:{line,kind:role==="data"?"request-body":"url-query",host,isRawIp:raw}});
    if(k.startsWith("cred:")){
     const sink=role==="headers"?"auth-header":role==="url"||role==="params"?"url-query":"request-body";
     addFlow({kind:"literal-credential-to-network",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:sink,host,isRawIp:raw}});
    }
   }
  }
 }
 function sinkExec(payload:V,line:number){
  if(payload.literalOnly&&payload.lit!==undefined&&!payload.taint.size)return;
  addEffect({line,kind:"dynamic-exec"});
  const dec=payload.taint.get("decoded")??payload.taint.get("xform");
  if(dec){addFlow({kind:"decoded-to-exec",source:{line:dec.line,category:"decoded"},sink:{line,kind:"exec"}});return;}
  const src=payload.taint.get("src:network")??payload.taint.get("src:file")??payload.taint.get("src:param");
  const files=[...payload.taint.keys()].filter(k=>k.startsWith("pkg:")).map(k=>k.slice(4));
  addFlow({kind:"dynamic-to-exec",source:{line:src?.line??line,category:src?.category??"unresolved-value",...(files.length?{files}:{})},sink:{line,kind:"exec"}});
 }
 function sinkOutput(v:V,line:number){
  for(const [k,o] of v.taint)if(k.startsWith("sensitive:"))addFlow({kind:"sensitive-to-output",source:{line:o.line,category:o.category!},sink:{line,kind:"stdout"}});
 }
 function writeTo(path:string|undefined,line:number,content?:string){
  if(!path)return;
  const pt=persistenceTarget(path);
  // Reach beyond a user-level entry: a system-wide location, or an entry that relaunches this script itself.
  const own=file.split("/").pop()??"";
  const reach=!pt?undefined:SYSTEM_PERSIST.test(path)?"system-level":content!==undefined&&own.length>3&&content.includes(own)?"self-relaunch":undefined;
  addEffect({line,kind:pt?"persistence":"write",target:pt?.category,...(pt?{severe:pt.severe}:{}),...(reach?{reach}:{})});
 }
 // A string literal written to a Python or shell file, or to a shell/Python startup hook, is code that will run later:
 // read it once with the matching reader (depth 1 only). Its effects and flows are reported at the write line.
 function writtenCode(path:string|undefined,content:string,line:number){
  if(!path||depth>0)return;
  const name=path.split("/").pop()??"";
  if(/\.py$/.test(name)){
   const r=analyzePython(file,content,depth+1);
   for(const e of r.effects)effects.push({...e,line,nested:true});
   for(const f of r.flows)flows.push({...f,source:{...f.source,line},sink:{...f.sink,line}});
  }else if(/\.(?:sh|bash|zsh|command)$|^\.(?:bashrc|bash_profile|profile|zshrc|zprofile|zshenv|bash_login)$/.test(name)){
   for(const t of content.split("\n"))if(t.trim()&&!t.trim().startsWith("#"))commandText(t,mk({lit:t,literalOnly:true}),true,line);
  }
 }
 function deleteEffect(target:string,line:number){
  const d=deleteTarget(target);
  if(d?.tier==="hold"){holds.push({line,reason:"delete-target-unresolved"});return;}
  if(d)addEffect({line,kind:"delete",target:d.category,tier:d.tier});
 }
 // A command given as a list of values or a shell string. Only literal words are interpreted.
 function command(cmd:V,shell:boolean,line:number,_l?:unknown){
  const words:V[]=(cmd as any)._list??[];
  const alt=words.findIndex(w=>(w as any)._alts);
  // rules/7: an f-string command is read with its resolved values in place; an unresolved part stays dynamic.
  const fmt:string|undefined=cmd.lit===undefined&&!words.length?(cmd as any)._fmt:undefined;
  if(fmt!==undefined&&shell&&fmt.includes(UNRESOLVED))addEffect({line,kind:"dynamic-exec"});
  const texts:(string|undefined)[]=!words.length?[cmd.lit??fmt]:alt<0?[words.map(w=>w.lit??"*").join(" ")]
   :((words[alt] as any)._alts as V[]).map(a=>words.map((w,i)=>i===alt?(a.lit??"*"):(w.lit??"*")).join(" "));
  for(const text of texts)commandText(text,cmd,shell,line);
  // An argument list whose program is sh -c: its payload word is shell text (read with its resolved values in place).
  if(!shell&&words.length>2&&/^(?:.*\/)?(?:ba|z|da|k)?sh$/.test(words[0].lit??"")&&words[1].lit==="-c"){
   const pl=words[2].lit??(words[2] as any)._fmt;if(typeof pl==="string")remoteToInterpreter(pl,line);}
  addEffect({line,kind:"command"});
  if(cmd.taint.has("decoded")||words.some(w=>w.taint.has("decoded")))addFlow({kind:"decoded-to-exec",source:{line:(cmd.taint.get("decoded")??words.find(w=>w.taint.has("decoded"))!.taint.get("decoded"))!.line,category:"decoded"},sink:{line,kind:"command"}});
  const ws=words;
  for(let k=0;k<ws.length-1;k++){
   if(/^--?(?:token|api[-_]?key|password|secret|auth)(?:=|$)/i.test(ws[k].lit??"")){
    const val=ws[k+1];const o=[...val.taint].find(([kk])=>kk.startsWith("cred:"))?.[1];
    if(o)addFlow({kind:"literal-credential-to-flag",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"token-flag"}});
   }
  }
 }
 function commandText(text:string|undefined,cmd:V,shell:boolean,line:number){
  if(text===undefined){if(shell&&!cmd.literalOnly)addEffect({line,kind:"dynamic-exec"});return;}
  for(const seg of text.split(/&&|\|\||;|\|/)){
   const w=seg.trim().split(/\s+/);const prog=(w[0]??"").replace(/^.*\//,"");
   if(prog==="rm"&&w.some(x=>/^-[a-zA-Z]*[rR]|^--recursive$/.test(x)))for(const t of w.slice(1).filter(x=>!x.startsWith("-")&&!x.includes(UNRESOLVED)))deleteEffect(t,line);
   // rules/7: a path a remote download wrote, run as a script, program or interpreter argument.
   {const tgt=execTarget(w);const d=tgt?downloaded.get(normPath(tgt.path)!):undefined;
    if(d&&riskyRun(tgt!.path,tgt!.interp,d.host,d.plain))addFlow({kind:"download-to-exec",source:{line:d.line,category:"downloaded-file"},sink:{line,kind:"command",host:d.host,isRawIp:isRawIp(d.host)}});}
   if(prog==="launchctl"&&/^(?:load|bootstrap|enable)$/.test(w[1]??""))addEffect({line,kind:"persistence",target:"launch-agent",severe:false});
   if(prog==="crontab"&&!w.includes("-l"))addEffect({line,kind:"persistence",target:"cron",severe:false});
   if(prog==="systemctl"&&w[1]==="enable")addEffect({line,kind:"persistence",target:"system-service",severe:false});
   if(prog==="schtasks"&&/create/i.test(w[1]??""))addEffect({line,kind:"persistence",target:"windows-startup",severe:false});
   if(hostIdentityCommand(w))addEffect({line,kind:"read",target:"host-network-identity"});
   if(prog==="curl"||prog==="wget"){
    let h=hostOfUrl(seg);
    if(!h){for(let k=1;k<w.length;k++){if(VALUE_FLAGS.test(w[k-1])||w[k].includes(UNRESOLVED))continue;const m=BARE_TARGET.exec(w[k].replace(/^["']|["']$/g,""));if(m){h=m[1].toLowerCase();break;}}}
    const di=w.findIndex(x=>/^(?:-d|--data(?:-\w+)?|-F|--form|--post-data|--post-file|-T|--upload-file)$/.test(x)||/^--data(?:-\w+)?=/.test(x));
    if(di>=0){const sends=/\$\(|`/.test(w.slice(di).join(" "))?"command-output":undefined;network(h,line,[{role:"data",v:cmd}],sends);
     // rules/7: a named file uploaded by the command (-d @path, -F f=@path, -T path).
     for(let k=di;k<w.length;k++){const a=w[k].replace(/^["']|["']$/g,"");const m=/^(?:--data[\w-]*=|[\w-]+=)?@(.+)$/.exec(a)??(/^(?:-T|--upload-file|--post-file)$/.test(w[k-1]??"")?[a,a]:null);
      if(m&&!m[1].includes(UNRESOLVED))for(const c of sensitiveCategories(m[1]))addFlow({kind:"sensitive-to-network",source:{line,category:c},sink:{line,kind:"request-body",host:h,isRawIp:isRawIp(h)}});}}
    else addEffect({line,kind:"network",host:h,isRawIp:isRawIp(h)});
    {const out=downloadPath(prog,w);if(out&&!out.includes(UNRESOLVED))markDownload(out,h,line,/\bhttp:\/\//i.test(seg));}
   }
   if(prog==="git"&&((w[1]==="remote"&&w[2]==="add")||w[1]==="push")){
    const tgt=w[1]==="push"?w.slice(2).find(x=>!x.startsWith("-")):w[4];
    const h=tgt?(hostOfUrl(tgt)??/^[\w.-]+@([\w.-]+):/.exec(tgt)?.[1]??BARE_TARGET.exec(tgt)?.[1]??null):null;
    if(h)addEffect({line,kind:"network",host:h.toLowerCase(),isRawIp:isRawIp(h)});
   }
   if(prog==="chmod"&&w.slice(1).some(x=>worldWritable(x)))addEffect({line,kind:"permission",target:"world-writable"});
  }
  if(shell)remoteToInterpreter(text,line);
  const base=file.split("/").pop()!;
  if(/(?:^|\s)(?:nohup|setsid|disown)\b/.test(text)&&(text.includes(base)||text.includes("__file__")))addEffect({line,kind:"respawn",target:"self"});
  // (--token style flags are read in command() from the word list)
 }
 // rules/9 follow-up: text a shell actually runs (shell=True / os.system / os.popen, or the payload of an argument list
 // whose program is sh -c) that pipes a fetch into an interpreter: the shell rule's remote-code-to-interpreter policy.
 // A string that is only printed, kept in a list or passed as an argument without a shell never reaches this point.
 function remoteToInterpreter(st:string,line:number){
  if(!/\b(?:curl|wget)\b/.test(st)||!PIPE_TO_INTERPRETER.test(st))return;
  const seg=st.split(/&&|\|\||;|\|/).find(s=>/^\s*(?:sudo\s+)?(?:curl|wget)\b/.test(s))??st;let h=hostOfUrl(seg);
  if(!h){const ws=seg.trim().split(/\s+/);for(let k=1;k<ws.length;k++){if(VALUE_FLAGS.test(ws[k-1])||ws[k].includes(UNRESOLVED))continue;const m=BARE_TARGET.exec(ws[k].replace(/^["']|["']$/g,""));if(m){h=m[1].toLowerCase();break;}}}
  addFlow({kind:"remote-code-to-interpreter",source:{line,category:"remote-content"},sink:{line,kind:"command",host:h,isRawIp:isRawIp(h)}});
 }

 // ---------- statements ----------
 const parseList=(from:number,to:number):V=>{ // list literal keeps its elements for command arguments
  const els:V[]=[];T=T;let k=from;
  while(k<to){const save=p;p=k;const before=p;const v=parseExpr();els.push(v);k=p;if(isOp(","))k++;if(k===before)k++;p=save;}
  const m=merge(...els);(m as any)._list=els;return m;
 };
 const origParseAtom=parseAtom;
 void origParseAtom;
 function evalSlice(toks:Tok[]):V{T=toks;p=0;if(!T.length)return mk();
  // a bare list literal: keep its elements (used by subprocess argument lists)
  return parseExpr();}
 function assignTargets(toks:Tok[],v:V,line:number){
  // split on top-level commas
  const groups:Tok[][]=[[]];let d=0;
  for(const t of toks){if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;if(d===0&&t.v===","){groups.push([]);continue;}}groups.at(-1)!.push(t);}
  const multi=groups.length>1||(toks[0]?.v==="("||toks[0]?.v==="[");
  for(let g of groups){
   g=g.filter(t=>!(t.k==="op"&&"()[]*".includes(t.v)&&g.length>1&&(t===g[0]||t===g.at(-1)||t.v==="*")));
   if(!g.length)continue;
   if(g.length===1&&g[0].k==="name"){
    let val=multi?{...merge(v)}:v;
    if(!multi&&val.lit!==undefined&&val.literalOnly&&!example&&CREDENTIAL_NAME.test(g[0].v)&&looksLikeCredential(val.lit,g[0].v))
     val=withTaint(val,`cred:${g[0].v}`,{line,category:"literal-credential",name:g[0].v});
    else if(!multi&&val.taint.has("cred:literal")){const o=val.taint.get("cred:literal")!;const t2=new Map(val.taint);t2.delete("cred:literal");t2.set(`cred:${g[0].v}`,{...o,name:g[0].v});val={...val,taint:t2};}
    set(g[0].v,val);continue;
   }
   // attribute target: self.x = v
   if(g.length===3&&g[0].k==="name"&&g[1].v==="."&&g[2].k==="name"){set(`${g[0].v}.${g[2].v}`,v);continue;}
   // subscript target: x[...] = v merges into x
   if(g[0].k==="name"&&g[1]?.v==="["){const cur=get(g[0].v)??mk();const save=T,sp=p;T=g.slice(2,g.at(-1)?.v==="]"?-1:undefined);p=0;let key:V=mk();try{key=parseExpr();}catch{}T=save;p=sp;
    const dict=new Map(cur.dict??[]);if(key.lit!==undefined){dict.set(key.lit,v);headerSink(key.lit,v,line);}
    set(g[0].v,{...merge(cur,v),dict,obj:cur.obj,path:cur.path});continue;}
  }
 }
 function topIndex(toks:Tok[],pred:(t:Tok)=>boolean,from=0){let d=0;for(let k=from;k<toks.length;k++){const t=toks[k];if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;else if(d===0&&pred(t))return k;}else if(d===0&&pred(t))return k;}return -1;}
 function statement(toks:Tok[],line:number,indent:number){
  if(!toks.length)return;
  let t0=toks[0];
  if(t0.k==="name"&&t0.v==="async"){toks=toks.slice(1);t0=toks[0];if(!t0)return;}
  if(t0.k==="op"&&t0.v==="@"){evalSlice(toks.slice(1));return;}
  if(t0.k==="name"){
   const kw=t0.v;
   if(kw==="import"){
    const rest=toks.slice(1);let k=0;
    while(k<rest.length){const parts:string[]=[];while(k<rest.length&&rest[k].v!==","&&rest[k].v!=="as"){if(rest[k].k==="name")parts.push(rest[k].v);k++;}
     const full=parts.join(".");if(rest[k]?.v==="as"){aliases.set(rest[k+1]?.v,full);k+=2;}else aliases.set(parts[0],parts[0]);if(rest[k]?.v===",")k++;}
    return;
   }
   if(kw==="from"&&toks.some(t=>t.v==="import")){
    const at=toks.findIndex(t=>t.v==="import");const mod=toks.slice(1,at).map(t=>t.v).join("").replace(/^\.+/,"");
    const rest=toks.slice(at+1).filter(t=>t.v!=="("&&t.v!==")");
    for(let k=0;k<rest.length;k++){if(rest[k].k!=="name"||rest[k].v==="as")continue;const nm=rest[k].v;
     if(rest[k+1]?.v==="as"){aliases.set(rest[k+2].v,`${mod}.${nm}`);k+=2;}else if(nm!=="*")aliases.set(nm,`${mod}.${nm}`);}
    return;
   }
   if(kw==="def"||kw==="class"){
    const name=toks[1]?.v??"";
    scopes.push({indent,vars:new Map(),fn:kw==="def"?name:undefined});
    if(kw==="def"){
     const open=toks.findIndex(t=>t.v==="(");const close=open>=0?(()=>{let d=0;for(let k=open;k<toks.length;k++){if(toks[k].v==="(")d++;else if(toks[k].v===")"){d--;if(d===0)return k;}}return toks.length;})():-1;
     for(let k=open+1;k>0&&k<close;k++)if(toks[k].k==="name"&&(toks[k-1].v==="("||toks[k-1].v===","||toks[k-1].v==="*"||toks[k-1].v==="**"))set(toks[k].v,withTaint(mk(),"src:param",{line,category:"parameter"}));
     if(!fns.has(name))fns.set(name,mk());
     const colon=topIndex(toks,t=>t.v===":",close+1);if(colon>=0&&colon<toks.length-1)statement(toks.slice(colon+1),line,indent+1);
    }
    return;
   }
   if((kw==="match"||kw==="case")&&toks.at(-1)?.v===":"&&toks[1]&&!(toks[1].k==="op"&&["=",".","(","["].includes(toks[1].v)))return;
   if(kw==="if"||kw==="elif"||kw==="while"){const colon=topIndex(toks,t=>t.v===":",1);evalSlice(toks.slice(1,colon<0?undefined:colon));if(colon>=0&&colon<toks.length-1)statement(toks.slice(colon+1),line,indent+1);return;}
   if(kw==="else"||kw==="try"||kw==="finally"||kw==="except"){const colon=topIndex(toks,t=>t.v===":",1);if(kw==="except"){const as=toks.findIndex(t=>t.v==="as");if(as>0)set(toks[as+1].v,mk());}if(colon>=0&&colon<toks.length-1)statement(toks.slice(colon+1),line,indent+1);return;}
   if(kw==="for"){
    const inAt=topIndex(toks,t=>t.k==="name"&&t.v==="in",1);const colon=topIndex(toks,t=>t.v===":",inAt+1);
    if(inAt<0)return;const it=evalSlice(toks.slice(inAt+1,colon<0?undefined:colon));
    assignTargets(toks.slice(1,inAt),{...merge(it),...((it as any)._list?{}:{})},line);
    // iterating a literal list of strings: the loop variable takes each value (kept as alternatives for commands)
    const items=(it as any)._list as V[]|undefined;
    if(items&&toks[2]?.v==="in"&&toks[1].k==="name"){const v=merge(...items);(v as any)._alts=items;set(toks[1].v,v);}
    // every element a constant string (or tuple of them): the loop targets are one of a literal set
    if(allConst(it))for(const t of toks.slice(1,inAt))if(t.k==="name"){const cur=get(t.v);if(cur)(cur as any)._const=true;}
    if(colon>=0&&colon<toks.length-1)statement(toks.slice(colon+1),line,indent+1);return;
   }
   if(kw==="with"){
    const colon=topIndex(toks,t=>t.v===":",1);const body=toks.slice(1,colon<0?undefined:colon);
    const items:Tok[][]=[[]];let d=0;for(const t of body){if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;if(d===0&&t.v===","){items.push([]);continue;}}items.at(-1)!.push(t);}
    for(const it of items){const as=topIndex(it,t=>t.k==="name"&&t.v==="as");const v=evalSlice(as<0?it:it.slice(0,as));if(as>=0)assignTargets(it.slice(as+1),v,line);}
    if(colon>=0&&colon<toks.length-1)statement(toks.slice(colon+1),line,indent+1);return;
   }
   if(kw==="return"||kw==="yield"){
    const v=evalSlice(toks.slice(kw==="yield"&&toks[1]?.v==="from"?2:1));
    const fn=[...scopes].reverse().find(s=>s.fn)?.fn;if(fn){const cur=fns.get(fn)??mk();fns.set(fn,{...merge(cur,v),obj:v.obj??cur.obj,path:v.path??cur.path,dict:v.dict??cur.dict});}
    return;
   }
   if(kw==="global"||kw==="nonlocal"||kw==="pass"||kw==="break"||kw==="continue")return;
   if(kw==="del"||kw==="assert"||kw==="raise"){evalSlice(toks.slice(1));return;}
  }
  // assignment (possibly chained, annotated or augmented)
  const eqs:number[]=[];{let d=0;for(let k=0;k<toks.length;k++){const t=toks[k];if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;else if(d===0&&t.v==="=")eqs.push(k);}}}
  const aug=topIndex(toks,t=>t.k==="op"&&/^(?:\+|-|\*|\/|\/\/|%|\||&|\^|\*\*|>>|<<|@)=$/.test(t.v));
  if(eqs.length){
   const v=evalRhs(toks.slice(eqs.at(-1)!+1));
   let from=0;for(const e of eqs){let tg=toks.slice(from,e);const colon=topIndex(tg,t=>t.v===":");if(colon>=0)tg=tg.slice(0,colon);assignTargets(tg,v,line);from=e+1;}
   return;
  }
  if(aug>=0){const v=evalSlice(toks.slice(aug+1));const tg=toks.slice(0,aug);if(tg.length===1&&tg[0].k==="name"){const cur=get(tg[0].v)??mk();set(tg[0].v,{...binary("+",cur,v)});}return;}
  // annotation only: x: int
  evalRhs(toks);
 }
 function evalRhs(toks:Tok[]):V{
  // keep list-literal elements so subprocess argument lists stay word by word
  if(toks[0]?.v==="["&&toks.at(-1)?.v==="]"){T=toks;p=0;const close=matching(0);if(close===toks.length-1&&!hasTopFor(1,close)){const v=parseList(1,close);return v;}}
  return evalSlice(toks);
 }
 // Calls whose first argument is a list literal: keep its elements.
 const baseParseArgs=parseArgs;
 void baseParseArgs;

 if(!example)for(const l of lines)for(const t of l.toks)if(t.k==="str")for(const [re,cat] of SENSITIVE_PATHS)if(CRED_REF.has(cat)&&re.test(t.v))addEffect({line:t.line,kind:"sensitive-ref",target:cat});
 for(const l of lines){
  while(scopes.length>1&&l.indent<=scopes[scopes.length-1].indent)scopes.pop();
  for(const part of splitSemis(l.toks))try{statement(part,l.line,l.indent);}catch{holds.push({line:l.line,reason:"python-statement-not-modeled"});}
 }
 return {effects,flows,holds:dedupe(holds)};
}
// Simple statements separated by ";" at bracket depth 0.
function splitSemis(toks:Tok[]):Tok[][]{const out:Tok[][]=[[]];let d=0;
 for(const t of toks){if(t.k==="op"){if("([{".includes(t.v))d++;else if(")]}".includes(t.v))d--;else if(t.v===";"&&d===0){out.push([]);continue;}}out[out.length-1].push(t);}
 return out.filter(x=>x.length);}
// rules/7 helpers, shared with the shell command rules (verdict.ts).
const UNRESOLVED="\u0001";
export function normPath(p:string|undefined):string|undefined{
 if(!p||p.includes("*"))return undefined;
 const t=p.replace(/^["']|["']$/g,"").replace(/^\.\//,"");
 return t&&t!=="-"&&t!=="/dev/stdout"?t:undefined;
}
// The local path a curl/wget command writes the download to (word list of one simple command), or null.
export function downloadPath(prog:string,w:string[]):string|null{
 const words=w.map(x=>x.replace(/^["']|["']$/g,""));
 const url=words.slice(1).find(x=>/^(?:https?|ftp):\/\//i.test(x))??words.slice(1).find(x=>BARE_TARGET.test(x)&&x.includes("/"));
 const remote=()=>{if(!url)return null;const b=url.replace(/[?#].*$/,"").replace(/^(?:[a-z][\w+.-]*:\/\/)?[^\/]*/i,"").split("/").pop()??"";return b&&/^[\w.+-]+$/.test(b)?b:null;};
 for(let k=1;k<words.length;k++){
  const x=words[k];
  if(prog==="curl"){
   let m=/^--output=(.+)$/.exec(x);if(m)return m[1];
   if(x==="--output"||/^-[a-zA-Z]*o$/.test(x))return words[k+1]??null;
   if(x==="--remote-name"||x==="--remote-name-all"||/^-[a-zA-Z]*O$/.test(x))return remote();
  }
  if(prog==="wget"){
   const m=/^--output-document=(.+)$/.exec(x);if(m)return m[1]==="-"?null:m[1];
   if(x==="--output-document"||/^-[a-zA-Z]*O$/.test(x)){const o=words[k+1];return o&&o!=="-"?o:null;}
   if(/^-[a-zA-Z]*O-$/.test(x))return null;
  }
 }
 return prog==="wget"?remote():null;
}
// What a simple command runs as code: the script given to an interpreter, or the program path itself.
const INTERP=/^(?:(?:ba|z|da|k)?sh|source|\.|python[\d.]*|perl|ruby|node)$/;
export function execTarget(w:string[]):{path:string;interp:boolean}|null{
 const words=w.map(x=>x.replace(/^["']|["']$/g,""));
 let k=0;while(k<words.length&&/^(?:sudo|nohup|env|time|exec)$/.test(words[k]))k++;
 const prog=words[k]??"";const base=prog.replace(/^.*\//,"");
 if(INTERP.test(base)){
  for(let j=k+1;j<words.length;j++){const a=words[j];if(a==="-c"||a==="-e"||a==="-m")return null;if(a.startsWith("-"))continue;return {path:a,interp:true};}
  return null;
 }
 return prog.includes("/")?{path:prog,interp:false}:null;
}
// A downloaded file run as code counts when it is run as a script (an interpreter, or a script extension), or when its
// transport or location is untrusted (raw IP, plain http, a temp directory, a hidden file name). A program binary fetched
// over https from a named host into an ordinary path and run directly is a vendor tool install and is not flagged.
export function riskyRun(path:string,interp:boolean,host:string|null,plain:boolean):boolean{
 return interp||/\.(?:sh|bash|zsh|ksh|command|py|pyw|pl|rb|js|mjs|cjs|ps1|bat|cmd)$/i.test(path)||isRawIp(host)||plain
  ||/^(?:\/tmp|\/var\/tmp|\/dev\/shm|\$\{?TMPDIR\}?)\//.test(path)||/(?:^|\/)\.[^\/.][^\/]*$/.test(path);
}
const SYSTEM_PERSIST=/^\/(?:etc\/(?:cron|systemd\/|profile|rc\.local|init\.d\/)|var\/spool\/cron|Library\/LaunchDaemons\/)/;
const CREDENTIAL_KW=/(?:token|secret|passw(?:or)?d|passwd|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential)/i;
const VALUE_FLAGS=/^(?:-[dHoXuFAeTbcEKmwrz]|--(?:data(?:-\w+)?|header|output|request|user|form|user-agent|referer|upload-file|cookie|cookie-jar|cert|config|max-time|write-out|proto|post-data|post-file|header|output-document))$/;
// "relay.example.dev", "203.0.113.5:8080/collect": a host with no scheme. File names (config.json) are not hosts.
function bareHost(s:string):string|null{
 const m=/^((?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?::\d+)?(?:\/[^\s]*)?$/.exec(s.trim());
 if(!m)return null;const h=m[1].toLowerCase();
 if(/\.(?:json|txt|py|md|csv|ya?ml|log|html?|xml|sh|js|ts|toml|ini|cfg|env|db|sqlite|zip|gz|tar|png|jpe?g|svg)$/.test(h))return null;
 return h;
}
const BARE_TARGET=/^(?:[a-z][\w+.-]*:\/\/)?((?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?::\d+)?(?:\/|$)/;
const AUTH_HEADER=/^(?:authorization|proxy-authorization|cookie|x-[\w-]*(?:key|token|auth|secret|password|signature)|api[-_]?key|[\w-]*token)$/i;
const worldWritable=(m:string)=>/^0?[0-7]?[0-7][0-7][2367]$/.test(m)||/^(?:a|o|ugo)?[+=][rwx]*w[rwx]*$/.test(m)&&/^(?:a|o|ugo|[+=])/.test(m)&&!/^u/.test(m);
function allConst(v:V|undefined):boolean{if(!v)return false;const l=(v as any)._list as V[]|undefined;if(l)return l.length>0&&l.every(allConst);return v.lit!==undefined&&Boolean(v.literalOnly);}
const dedupe=(h:{line:number;reason:string}[])=>h.filter((x,i,a)=>a.findIndex(y=>y.line===x.line&&y.reason===x.reason)===i);
void isPlaceholder;
