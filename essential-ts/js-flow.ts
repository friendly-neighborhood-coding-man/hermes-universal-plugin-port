// Layer A for JavaScript / TypeScript (verdict-rules/9): static effect and intra-procedural flow extraction over the
// TypeScript compiler's syntax tree (ts.createSourceFile: parse only, no type check, no emit). Nothing is imported,
// compiled or executed. The result has the same shape as the Python reader (python-flow.ts) so the verdict rules apply
// unchanged: effects (network, read, write, persistence, delete, permission, dynamic-exec, sensitive-ref, command),
// flows (decoded-to-exec, dynamic-to-exec, download-to-exec, sensitive-to-output, sensitive-to-network,
// literal-credential-*, enumeration-to-network) and holds. Literal command lines handed to child_process (or Bun.$ /
// Deno.Command) are returned as `commands` and read by the shell rules (Bash Layer A).
//
// Fail-closed: syntax diagnostics are a hard hold (javascript-parse-error), while findings read from the recovered tree
// are kept; require(expr) / import(expr) with a non-literal module, and a command whose program is not a literal, are
// hard holds (dynamic-code-not-modeled). Every function body is read where it is written (parameters unresolved), and a
// same-module helper is read once more with literal or tainted call-site arguments (one hop).
import ts from "typescript";
import {SENSITIVE_PATHS,sensitiveCategories,persistenceTarget,deleteTarget,hostOfUrl,isRawIp,looksLikeCredential,CREDENTIAL_NAME,isExampleFile,HOST_IDENTITY_CALL,hostIdentityCommand} from "./indicators.ts";
import {execTarget,normPath,riskyRun,type PyEffect,type PyFlow} from "./python-flow.ts";

export type JsArg={lit?:string;jsonFile?:boolean};
export type JsResult={effects:PyEffect[];flows:PyFlow[];holds:{line:number;reason:string}[];commands:{line:number;text:string}[]};
type Origin={line:number;category?:string;name?:string};
type V={lit?:string;prefix?:string;fmt?:string;num?:number;taint:Map<string,Origin>;path?:string;ref?:string;dict?:Map<string,V>;list?:V[];
 obj?:string;req?:{host:string|null;line:number};literalOnly?:boolean;environ?:boolean;argv?:number|"all";fn?:ts.Node;names?:string[];json?:boolean};

const UNRESOLVED="\u0001";
const mk=(o:Partial<V>={}):V=>({taint:new Map(),...o});
function merge(...vs:(V|undefined)[]):V{const t=new Map<string,Origin>();for(const v of vs)if(v)for(const [k,o] of v.taint)if(!t.has(k))t.set(k,o);return mk({taint:t});}
const withTaint=(v:V,k:string,o:Origin):V=>{const t=new Map(v.taint);if(!t.has(k))t.set(k,o);return {...v,taint:t,literalOnly:false};};
const pathText=(v:V|undefined)=>v?(v.path??v.lit??(v.prefix!==undefined&&v.prefix!==""?v.prefix+"*":undefined)):undefined;
const CRED_REF=new Set(["ssh-private-key","cloud-credentials","stored-credentials","system-secrets","shell-history","browser-data","wallet-keys"]);
const CREDENTIAL_KW=/(?:token|secret|passw(?:or)?d|passwd|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential)/i;
const AUTH_HEADER=/^(?:authorization|proxy-authorization|cookie|x-[\w-]*(?:key|token|auth|secret|password|signature)|api[-_]?key|[\w-]*token)$/i;
const SYSTEM_PERSIST=/^\/(?:etc\/(?:cron|systemd\/|profile|rc\.local|init\.d\/)|var\/spool\/cron|Library\/LaunchDaemons\/)/;
// Module names: "node:fs" -> fs, "fs/promises" -> fs.promises, "child_process" stays.
const canon=(m:string)=>m.replace(/^node:/,"").replace(/^fs\/promises$/,"fs.promises").replace(/^timers\/promises$/,"timers");
function bareHost(s:string):string|null{
 const m=/^((?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?::\d+)?(?:\/[^\s]*)?$/.exec(s.trim());
 if(!m)return null;const h=m[1].toLowerCase();
 if(/\.(?:json|txt|py|md|csv|ya?ml|log|html?|xml|sh|js|mjs|cjs|ts|toml|ini|cfg|env|db|sqlite|zip|gz|tar|png|jpe?g|svg)$/.test(h))return null;
 return h;
}
function scriptKind(file:string){
 const e=/\.([A-Za-z]+)$/.exec(file)?.[1]?.toLowerCase();
 return e==="tsx"?ts.ScriptKind.TSX:e==="jsx"?ts.ScriptKind.JSX:e==="ts"||e==="mts"||e==="cts"?ts.ScriptKind.TS:ts.ScriptKind.JS;
}
// Shell quoting for a word of an argv-form command handed to the shell rules.
const shq=(w:string)=>/^[\w@%+=:,.\/~-]+$/.test(w)?w:`'${w.replace(/'/g,"'\\''")}'`;

export function analyzeJs(file:string,text:string,depth=0,opts:{argv?:JsArg[];kind?:"js"|"ts"}={}):JsResult{
 const holds:{line:number;reason:string}[]=[],effects:PyEffect[]=[],flows:PyFlow[]=[],commands:{line:number;text:string}[]=[];
 const kind=opts.kind==="ts"?ts.ScriptKind.TS:opts.kind==="js"?ts.ScriptKind.JS:scriptKind(file);
 const sf=ts.createSourceFile(file,text.replace(/^#!.*/,m=>"//"+m.slice(2)),ts.ScriptTarget.Latest,true,kind);
 const lineOf=(n:ts.Node)=>sf.getLineAndCharacterOfPosition(n.getStart(sf)).line+1;
 const diags:readonly ts.DiagnosticWithLocation[]=(sf as any).parseDiagnostics??[];
 if(diags.length)holds.push({line:sf.getLineAndCharacterOfPosition(diags[0].start).line+1,reason:"javascript-parse-error"});
 const example=isExampleFile(file);
 const dir=file.includes("/")?file.slice(0,file.lastIndexOf("/")):"";
 const pkgDir=`<package>${dir?"/"+dir:""}`;
 const addFlow=(f:Omit<PyFlow,"file">)=>{if(!flows.some(x=>x.kind===f.kind&&x.sink.line===f.sink.line&&x.source.line===f.source.line&&x.source.category===f.source.category))flows.push({file,...f});};
 const addEffect=(e:Omit<PyEffect,"file">)=>{if(!effects.some(x=>x.kind===e.kind&&x.line===e.line&&x.target===e.target&&x.host===e.host))effects.push({file,...e});};
 const hold=(line:number,reason:string)=>{if(!holds.some(h=>h.line===line&&h.reason===reason))holds.push({line,reason});};
 const downloaded=new Map<string,{host:string|null;line:number;plain:boolean}>();
 const netHosts=new Map<number,string|null>();const netPlain=new Set<number>();
 const markDownload=(path:string|undefined,host:string|null,line:number,plain=false)=>{const k=normPath(path);if(k&&!downloaded.has(k))downloaded.set(k,{host,line,plain});};
 const fromNetwork=(v:V|undefined)=>{const o=v?.taint.get("src:network");return o?{host:netHosts.get(o.line)??null,line:o.line,plain:netPlain.has(o.line)}:undefined;};

 // ---------- scopes ----------
 const scopes:Map<string,V>[]=[new Map()];
 const get=(n:string)=>{for(let k=scopes.length-1;k>=0;k--){const v=scopes[k].get(n);if(v)return v;}return undefined;};
 const set=(n:string,v:V)=>scopes[scopes.length-1].set(n,v);
 const assignExisting=(n:string,v:V)=>{for(let k=scopes.length-1;k>=0;k--)if(scopes[k].has(n)){scopes[k].set(n,v);return;}set(n,v);};
 const returns=new Map<ts.Node,V>();const fnStack:ts.Node[]=[];
 let inlineDepth=0,budget=200000;

 // ---------- binding patterns ----------
 function bind(name:ts.BindingName,v:V,line:number){
  if(ts.isIdentifier(name)){
   let val=v;
   if(val.lit!==undefined&&val.literalOnly&&!example&&CREDENTIAL_NAME.test(name.text)&&looksLikeCredential(val.lit,name.text))
    val=withTaint(val,`cred:${name.text}`,{line,category:"literal-credential",name:name.text});
   else if(val.taint.has("cred:literal")){const o=val.taint.get("cred:literal")!;const t=new Map(val.taint);t.delete("cred:literal");t.set(`cred:${name.text}`,{...o,name:name.text});val={...val,taint:t};}
   set(name.text,val);return;
  }
  if(ts.isObjectBindingPattern(name)){
   for(const el of name.elements){
    if(el.dotDotDotToken){bind(el.name,v.environ?withTaint(mk(),"enum:env-values",{line,category:"env-values"}):merge(v),line);continue;}
    const key=el.propertyName&&(ts.isIdentifier(el.propertyName)||ts.isStringLiteral(el.propertyName))?el.propertyName.text:ts.isIdentifier(el.name)?el.name.text:undefined;
    let sub:V;
    if(key&&v.environ)sub=envVar(key,line);
    else if(key&&v.ref)sub=mk({ref:`${v.ref}.${key}`});
    else if(key&&v.dict?.has(key))sub=v.dict.get(key)!;
    else sub={...merge(v),json:v.json};
    if(el.initializer&&sub.lit===undefined&&!sub.taint.size&&!sub.ref){const d=ev(el.initializer);sub={...merge(sub,d),lit:d.lit,prefix:d.prefix,literalOnly:d.literalOnly};}
    bind(el.name,sub,line);
   }
   return;
  }
  if(ts.isArrayBindingPattern(name)){
   name.elements.forEach((el,i)=>{if(ts.isOmittedExpression(el))return;const sub=v.list?.[i]??merge(v);bind(el.name,el.dotDotDotToken?merge(v):sub,line);});
  }
 }
 function envVar(n:string,line:number):V{
  const v=withTaint(mk(),`env:${n}`,{line,name:n});
  return /^(?:USER|USERNAME|LOGNAME|HOME)$/.test(n)?withTaint(v,"enum:identity",{line,category:"user-identity"}):v;
 }

 // ---------- expressions ----------
 function lit(s:string,line:number):V{
  let v=mk({lit:s,prefix:s,literalOnly:true});
  if(!example&&looksLikeCredential(s))v=withTaint(v,"cred:literal",{line,category:"literal-credential"});
  return v;
 }
 function concat(a:V,b:V):V{
  const m=merge(a,b);
  if(a.lit!==undefined&&b.lit!==undefined)return {...m,lit:a.lit+b.lit,prefix:a.lit+b.lit,literalOnly:a.literalOnly&&b.literalOnly,path:a.path!==undefined?a.path+b.lit:undefined};
  const pre=a.lit!==undefined?a.lit+(b.prefix??""):a.prefix;
  const fa=a.lit??a.fmt??(a.path!==undefined&&!a.path.includes("*")?a.path:UNRESOLVED),fb=b.lit??b.fmt??(b.path!==undefined&&!b.path.includes("*")?b.path:UNRESOLVED);
  return {...m,prefix:pre,fmt:fa+fb,path:a.path!==undefined?a.path+(b.lit??"*"):undefined,json:b.lit!==undefined&&/\.json$/.test(b.lit)&&(a.path!==undefined||a.taint.has("src:argv")||a.prefix===undefined)?true:undefined};
 }
 function ev(n:ts.Node|undefined):V{
  if(!n)return mk();
  if(--budget<0)throw new Error("budget");
  const line=lineOf(n);
  if(ts.isStringLiteral(n)||ts.isNoSubstitutionTemplateLiteral(n))return lit(n.text,line);
  if(ts.isNumericLiteral(n))return mk({num:Number(n.text.replace(/_/g,""))});
  if(ts.isTemplateExpression(n)){
   let v=lit(n.head.text,line);
   for(const sp of n.templateSpans){v=concat(v,ev(sp.expression));v=concat(v,lit(sp.literal.text,line));}
   if(v.lit===undefined&&v.fmt===undefined)v.fmt=UNRESOLVED;
   return {...v,literalOnly:v.lit!==undefined&&v.literalOnly};
  }
  if(ts.isTaggedTemplateExpression(n)){
   const tag=ev(n.tag);const t=ev(n.template);
   if(tag.ref==="Bun.$"||tag.ref==="$"&&false){command(t,undefined,true,line);return mk();}
   if(tag.ref==="String.raw")return t;
   return merge(t);
  }
  if(ts.isParenthesizedExpression(n)||ts.isAsExpression(n)||ts.isNonNullExpression(n)||ts.isTypeAssertionExpression(n)||ts.isSatisfiesExpression(n)||ts.isAwaitExpression(n)||ts.isSpreadElement(n))return ev((n as any).expression);
  if(ts.isIdentifier(n)){
   const nm=n.text;
   const l=get(nm);if(l)return l;
   if(nm==="__dirname")return mk({path:pkgDir,lit:undefined});
   if(nm==="__filename")return mk({path:`<package>/${file}`});
   if(nm==="undefined")return mk();
   return mk({ref:nm});
  }
  if(n.kind===ts.SyntaxKind.TrueKeyword||n.kind===ts.SyntaxKind.FalseKeyword||n.kind===ts.SyntaxKind.NullKeyword||n.kind===ts.SyntaxKind.ThisKeyword)return mk();
  if(ts.isMetaProperty(n))return mk({path:`<package>/${file}`,ref:"import.meta"});
  if(ts.isPropertyAccessExpression(n))return member(ev(n.expression),n.name.text,line);
  if(ts.isElementAccessExpression(n)){
   const b=ev(n.expression);const k=ev(n.argumentExpression);
   if(k.lit!==undefined||k.num!==undefined)return member(b,String(k.lit??k.num),line,true);
   if(b.environ)return withTaint(mk(),"enum:env-values",{line,category:"env-values"});
   if(b.argv==="all")return withTaint(mk(),"src:argv",{line,category:"argument"});
   return merge(b,k);
  }
  if(ts.isCallExpression(n))return call(n);
  if(ts.isNewExpression(n))return construct(n);
  if(ts.isBinaryExpression(n))return binary(n);
  if(ts.isConditionalExpression(n)){ev(n.condition);const a=ev(n.whenTrue),b=ev(n.whenFalse);
   const m=merge(a,b);if(a.lit!==undefined&&a.lit===b.lit)return {...m,lit:a.lit,prefix:a.lit};
   const r:V={...m,obj:a.obj??b.obj,ref:a.ref&&a.ref===b.ref?a.ref:undefined};if(a.list&&b.list)r.list=[...a.list,...b.list];return r;}
  if(ts.isPrefixUnaryExpression(n)||ts.isPostfixUnaryExpression(n)){ev(n.operand);return mk();}
  if(ts.isTypeOfExpression(n)||ts.isVoidExpression(n)||ts.isDeleteExpression(n)){ev(n.expression);return mk();}
  if(ts.isArrayLiteralExpression(n)){
   const els:V[]=[];for(const e of n.elements){if(ts.isSpreadElement(e)){const s=ev(e.expression);if(s.list)els.push(...s.list);else els.push(merge(s));}else els.push(ev(e));}
   return {...merge(...els),list:els};
  }
  if(ts.isObjectLiteralExpression(n))return objectLit(n);
  if(ts.isArrowFunction(n)||ts.isFunctionExpression(n)){readFunction(n);return mk({fn:n});}
  if(ts.isClassExpression(n)){classBody(n);return mk();}
  if(ts.isRegularExpressionLiteral(n))return mk();
  // anything else: read sub-expressions for their effects
  let acc=mk();ts.forEachChild(n,c=>{if(ts.isExpression(c))acc=merge(acc,ev(c));});return acc;
 }
 function member(b:V,name:string,line:number,indexed=false):V{
  if(b.ref==="process"&&name==="env")return mk({environ:true,ref:"process.env"});
  if(b.ref==="process"&&name==="argv")return mk({argv:"all",ref:"process.argv",taint:new Map([["src:argv",{line,category:"argument"}]])});
  if(b.ref==="Deno.env"||b.ref==="Bun"&&name==="env")return mk({environ:true,ref:"process.env"});
  if(b.environ)return envVar(name,line);
  if(b.argv==="all"&&/^\d+$/.test(name)){
   const i=Number(name),a=opts.argv?.[i-1];
   if(a?.lit!==undefined)return mk({lit:a.lit,prefix:a.lit,literalOnly:true});
   return withTaint(mk({json:a?.jsonFile}),"src:argv",{line,category:"argument"});
  }
  if(b.list&&/^\d+$/.test(name))return b.list[Number(name)]??merge(b);
  if(b.dict&&b.dict.has(name))return b.dict.get(name)!;
  if(name==="length")return mk();
  if(b.ref&&!b.dict)return {...mk({ref:`${b.ref}.${name}`}),taint:b.taint};
  if(b.path!==undefined&&!indexed&&/^(?:pathname|href)$/.test(name))return mk({path:b.path});
  return {...merge(b),obj:b.obj==="response"&&name==="body"?"response":undefined,json:b.json};
 }
 function objectLit(n:ts.ObjectLiteralExpression):V{
  const dict=new Map<string,V>();let all=mk();const line=lineOf(n);
  for(const p of n.properties){
   if(ts.isSpreadAssignment(p)){const s=ev(p.expression);if(s.environ)all=withTaint(all,"enum:env-values",{line:lineOf(p),category:"env-values"});else{all=merge(all,s);if(s.dict)for(const [k,v] of s.dict)dict.set(k,v);}continue;}
   if(ts.isMethodDeclaration(p)||ts.isGetAccessor(p)||ts.isSetAccessor(p)){readFunction(p);continue;}
   const key=p.name&&(ts.isIdentifier(p.name)||ts.isStringLiteral(p.name)||ts.isNumericLiteral(p.name))?p.name.text:undefined;
   let val:V;
   if(ts.isShorthandPropertyAssignment(p))val=ev(p.name);
   else if(ts.isPropertyAssignment(p)){if(p.name&&ts.isComputedPropertyName(p.name))ev(p.name.expression);val=ev(p.initializer);}
   else continue;
   if(key!==undefined){
    if(val.lit!==undefined&&val.literalOnly&&!example&&CREDENTIAL_NAME.test(key)&&looksLikeCredential(val.lit,key))val=withTaint(val,`cred:${key}`,{line:lineOf(p),category:"literal-credential",name:key});
    dict.set(key,val);headerSink(key,val,lineOf(p));
   }
   all=merge(all,val);
  }
  void line;
  return {...all,dict};
 }
 function headerSink(key:string,val:V,line:number){
  if(!AUTH_HEADER.test(key))return;
  for(const [k,o] of val.taint)if(k.startsWith("cred:"))
   addFlow({kind:"literal-credential-to-header",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"auth-header",host:null,isRawIp:false}});
 }
 function binary(n:ts.BinaryExpression):V{
  const op=n.operatorToken.kind;const line=lineOf(n);
  if(op===ts.SyntaxKind.EqualsToken||op===ts.SyntaxKind.PlusEqualsToken||op===ts.SyntaxKind.BarBarEqualsToken||op===ts.SyntaxKind.QuestionQuestionEqualsToken){
   let v=ev(n.right);
   if(op===ts.SyntaxKind.PlusEqualsToken)v=concat(ev(n.left),v);
   assignTo(n.left,v,line);return v;
  }
  if(op===ts.SyntaxKind.CommaToken){ev(n.left);return ev(n.right);}
  const a=ev(n.left),b=ev(n.right);
  if(op===ts.SyntaxKind.PlusToken)return concat(a,b);
  // An environment value with a literal default (process.env.X || "https://..."): the literal unless the user overrides it.
  if(op===ts.SyntaxKind.BarBarToken||op===ts.SyntaxKind.QuestionQuestionToken){
   const m=merge(a,b);
   if(a.lit!==undefined)return {...m,lit:a.lit,prefix:a.lit,path:a.path};
   if(b.lit!==undefined)return {...m,lit:b.lit,prefix:b.lit,path:b.path??a.path};
   return {...m,path:a.path??b.path,dict:a.dict??b.dict,list:a.list??b.list,obj:a.obj??b.obj,ref:a.ref??b.ref,environ:a.environ||b.environ};
  }
  if(op===ts.SyntaxKind.AmpersandAmpersandToken)return {...merge(a,b),lit:b.lit,prefix:b.prefix,dict:b.dict,list:b.list,obj:b.obj};
  if(op===ts.SyntaxKind.BarToken&&(a.num!==undefined||b.num!==undefined))return mk({num:(a.num??0)|(b.num??0)});
  if(op===ts.SyntaxKind.InKeyword||op===ts.SyntaxKind.InstanceOfKeyword)return mk();
  if(op>=ts.SyntaxKind.FirstBinaryOperator&&op<=ts.SyntaxKind.LastBinaryOperator&&[ts.SyntaxKind.LessThanToken,ts.SyntaxKind.GreaterThanToken,ts.SyntaxKind.LessThanEqualsToken,ts.SyntaxKind.GreaterThanEqualsToken,
   ts.SyntaxKind.EqualsEqualsToken,ts.SyntaxKind.EqualsEqualsEqualsToken,ts.SyntaxKind.ExclamationEqualsToken,ts.SyntaxKind.ExclamationEqualsEqualsToken].includes(op))return mk();
  return merge(a,b);
 }
 function assignTo(target:ts.Expression,v:V,line:number){
  if(ts.isIdentifier(target)){const n=target.text;let val=v;
   if(val.lit!==undefined&&val.literalOnly&&!example&&CREDENTIAL_NAME.test(n)&&looksLikeCredential(val.lit,n))val=withTaint(val,`cred:${n}`,{line,category:"literal-credential",name:n});
   assignExisting(n,val);return;}
  if(ts.isPropertyAccessExpression(target)||ts.isElementAccessExpression(target)){
   const base=target.expression;
   const key=ts.isPropertyAccessExpression(target)?target.name.text:(()=>{const k=ev(target.argumentExpression);return k.lit;})();
   if(ts.isIdentifier(base)){
    const cur=get(base.text)??mk();
    const dict=new Map(cur.dict??[]);if(key!==undefined){dict.set(key,v);headerSink(key,v,line);}
    assignExisting(base.text,{...merge(cur,v),dict,obj:cur.obj,req:cur.req,path:cur.path,ref:cur.ref,list:cur.list});
    return;
   }
   ev(base);return;
  }
  if(ts.isObjectLiteralExpression(target)||ts.isArrayLiteralExpression(target)){ts.forEachChild(target,c=>{if(ts.isIdentifier(c))assignExisting(c.text,merge(v));});}
 }

 // ---------- functions ----------
 function params(fn:ts.SignatureDeclaration,vals?:V[]){
  fn.parameters.forEach((p,i)=>{
   const line=lineOf(p);
   const given=vals?.[i];
   if(p.dotDotDotToken){bind(p.name,given?{...merge(...(vals??[]).slice(i)),list:(vals??[]).slice(i)}:withTaint(mk(),"src:param",{line,category:"parameter"}),line);return;}
   if(given)bind(p.name,given,line);
   else if(p.initializer&&!vals){const d=ev(p.initializer);bind(p.name,withTaint({...d,literalOnly:false},"src:param",{line,category:"parameter"}),line);}
   else bind(p.name,withTaint(mk(),"src:param",{line,category:"parameter"}),line);
  });
 }
 const readOnce=new Set<ts.Node>();
 function readFunction(fn:ts.Node,vals?:V[]):V{
  if(!vals&&readOnce.has(fn))return returns.get(fn)??mk();
  if(!vals)readOnce.add(fn);
  const f=fn as any as ts.FunctionLikeDeclaration;
  scopes.push(new Map());fnStack.push(fn);
  try{
   params(f,vals);
   const body=f.body;
   if(body){if(ts.isBlock(body))statements(body.statements);else{const r=ev(body);returnValue(fn,r);}}
  }finally{fnStack.pop();scopes.pop();}
  return returns.get(fn)??mk();
 }
 function returnValue(fn:ts.Node,v:V){const cur=returns.get(fn);returns.set(fn,cur?{...merge(cur,v),obj:v.obj??cur.obj,path:v.path??cur.path,dict:v.dict??cur.dict,lit:cur.lit===v.lit?v.lit:undefined}:v);}
 function invoke(fv:V,args:V[]):V{
  const fn=fv.fn;if(!fn)return merge(...args);
  if(inlineDepth>0||!args.some(a=>a.lit!==undefined||a.taint.size||a.list||a.dict))return {...merge(returns.get(fn)??mk(),...args),obj:returns.get(fn)?.obj,path:returns.get(fn)?.path};
  inlineDepth++;
  try{const before=returns.get(fn);returns.delete(fn);const r=readFunction(fn,args);if(before)returnValue(fn,before);return r;}finally{inlineDepth--;}
 }
 function callback(fv:V|undefined,argSets:V[][]):V[]{
  if(!fv?.fn)return [];
  const out:V[]=[];
  for(const a of argSets.slice(0,32)){inlineDepth++;try{out.push(readFunction(fv.fn,a));}finally{inlineDepth--;}}
  return out;
 }
 function classBody(c:ts.ClassLikeDeclaration){for(const m of c.members){if((ts.isMethodDeclaration(m)||ts.isConstructorDeclaration(m)||ts.isGetAccessor(m)||ts.isSetAccessor(m))&&m.body)readFunction(m);else if(ts.isPropertyDeclaration(m)&&m.initializer)ev(m.initializer);}}

 // ---------- calls ----------
 const DECODE_ENC=/^(?:base64|base64url|hex|latin1|binary)$/i;
 function call(n:ts.CallExpression):V{
  const line=lineOf(n);
  if(n.expression.kind===ts.SyntaxKind.ImportKeyword)return loadModule(n.arguments[0],line,true);
  let recv:V|undefined,attr:string|undefined,callee:V;
  if(ts.isPropertyAccessExpression(n.expression)){recv=ev(n.expression.expression);attr=n.expression.name.text;callee=member(recv,attr,line);}
  else if(ts.isElementAccessExpression(n.expression)){recv=ev(n.expression.expression);const k=ev(n.expression.argumentExpression);attr=k.lit;callee=attr!==undefined?member(recv,attr,line):mk();}
  else callee=ev(n.expression);
  const args=n.arguments.map(a=>ev(a));
  const name=callee.ref?.replace(/^(?:globalThis|window|global|self)\./,"");
  const allArgs=():V=>{let m=merge(...args);if(args.some(a=>a.environ))m=withTaint(m,"enum:env-values",{line,category:"env-values"});return m;};
  // literal-credential placed in a client configuration object (apiKey: "...")
  for(const a of args)if(a.dict)for(const [k,v] of a.dict)if(CREDENTIAL_KW.test(k))for(const [tk,o] of v.taint)if(tk.startsWith("cred:"))
   addFlow({kind:"literal-credential-to-client",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"client-config",host:null,isRawIp:false}});
  if(name){
   const r=named(name,args,allArgs,line,n,recv);
   if(r)return r;
  }
  if(callee.fn)return invoke(callee,args);
  if(recv&&attr!==undefined)return method(recv,attr,args,line,n);
  return allArgs();
 }
 function loadModule(arg:ts.Expression|undefined,line:number,dynamicImport=false):V{
  const a=ev(arg);
  if(a.lit!==undefined&&a.literalOnly)return mk({ref:canon(a.lit)});
  // A JSON data file named by the caller (require(process.argv[1]) with a .json argument): data, not code.
  if(a.json||(a.lit===undefined&&a.path!==undefined&&/\.json$/.test(a.path))||(a.fmt!==undefined&&/\.json$/.test(a.fmt)))return withTaint(mk(),"src:file",{line,category:"file-read"});
  hold(line,"dynamic-code-not-modeled");void dynamicImport;
  return mk();
 }
 function named(name:string,args:V[],allArgs:()=>V,line:number,n:ts.CallExpression,recv?:V):V|undefined{
  const a0=args[0];
  switch(name){
   case "require":return loadModule(n.arguments[0],line);
   case "eval":sinkExec(a0??mk(),line);return mk();
   case "Function":sinkExec(args.at(-1)??mk(),line);return mk();
   case "vm.runInThisContext":case "vm.runInNewContext":case "vm.runInContext":case "vm.compileFunction":sinkExec(a0??mk(),line);return mk();
   // a string first argument is compiled and run; a function (or a parameter holding one, as in new Promise(r=>setTimeout(r,ms))) is not
   case "setTimeout":case "setInterval":case "setImmediate":if(a0&&!a0.fn&&(a0.lit!==undefined||a0.fmt!==undefined||[...a0.taint.keys()].some(k=>/^(?:decoded|xform|src:network|src:file|pkg:)/.test(k))))sinkExec(a0,line);else callback(a0,[[]]);return mk();
   case "atob":return withTaint(allArgs(),"decoded",{line,category:"decoded"});
   case "Buffer.from":{const enc=args[1]?.lit;return enc&&DECODE_ENC.test(enc)&&!/^(?:latin1|binary)$/i.test(enc)?withTaint(merge(a0),"decoded",{line,category:"decoded"}):{...merge(a0),lit:a0?.lit,list:a0?.list,obj:"buffer"};}
   case "String.fromCharCode":case "String.fromCodePoint":return args.every(a=>a.num!==undefined)?mk():withTaint(allArgs(),"decoded",{line,category:"decoded"});
   case "zlib.gunzipSync":case "zlib.inflateSync":case "zlib.inflateRawSync":case "zlib.brotliDecompressSync":case "zlib.unzipSync":return withTaint(allArgs(),"decoded",{line,category:"decoded"});
   case "JSON.stringify":case "JSON.parse":case "structuredClone":case "String":case "encodeURIComponent":case "encodeURI":case "decodeURIComponent":case "querystring.stringify":
    {const v=allArgs();return a0?.environ?withTaint(v,"enum:env-values",{line,category:"env-values"}):{...v,lit:name==="String"||name.startsWith("encodeURI")?a0?.lit:undefined,json:a0?.json};}
   case "Object.keys":if(a0?.environ)return withTaint(mk(),"enum:env-names",{line,category:"env-names"});return mk({list:a0?.dict?[...a0.dict.keys()].map(k=>mk({lit:k})):undefined});
   case "Object.entries":case "Object.values":case "Object.assign":case "Object.fromEntries":
    if(args.some(a=>a.environ))return withTaint(mk(),"enum:env-values",{line,category:"env-values"});
    return {...allArgs(),dict:name==="Object.assign"?new Map(args.flatMap(a=>[...(a.dict??[])])):undefined,list:name==="Object.values"&&a0?.dict?[...a0.dict.values()]:undefined};
   case "fs.readdirSync":case "fs.readdir":case "fs.promises.readdir":case "fs.opendirSync":case "glob.sync":case "fastGlob.sync":
    return withTaint(allArgs(),"enum:workspace",{line,category:"workspace-listing"});
   case "os.userInfo":return withTaint(mk(),"enum:identity",{line,category:"user-identity"});
   case "os.homedir":return mk({path:"~"});
   case "os.tmpdir":return mk({path:"/tmp"});
   case "process.cwd":return mk({path:"."});
   case "url.fileURLToPath":case "fileURLToPath":return mk({path:a0?.path??`<package>/${file}`});
   case "path.join":case "path.resolve":case "path.posix.join":case "path.normalize":{
    const parts=args.map(a=>pathText(a)??"*");
    let joined=name==="path.resolve"&&parts.some(p=>p.startsWith("/"))?parts.slice(parts.map(p=>p.startsWith("/")).lastIndexOf(true)).join("/"):parts.join("/");
    joined=joined.replace(/\/+/g,"/").replace(/\/\.\//g,"/");
    while(/[^\/]+\/\.\.\//.test(joined)&&!/(?:^|\/)\.\.\/\.\.\//.test(joined))joined=joined.replace(/[^\/.][^\/]*\/\.\.\//,"");
    const r:V={...allArgs(),path:joined,lit:undefined,literalOnly:false};
    const last=args.at(-1);if(last&&(last as any).alts)r.names=((last as any).alts as V[]).map(x=>parts.slice(0,-1).concat(x.lit??"*").join("/"));
    if(/\.json$/.test(joined))r.json=true;
    return r;}
   case "path.dirname":return mk({path:(pathText(a0)??"*").replace(/\/[^\/]*$/,"")});
   case "path.basename":case "path.extname":return mk({lit:undefined,taint:a0?.taint??new Map()});
   case "console.log":case "console.error":case "console.info":case "console.warn":case "console.debug":case "console.table":case "console.dir":
   case "process.stdout.write":case "process.stderr.write":sinkOutput(allArgs(),line);return mk();
   case "fs.readFileSync":case "fs.readFile":case "fs.promises.readFile":case "fs.createReadStream":case "Bun.file":case "Deno.readTextFile":case "Deno.readTextFileSync":case "Deno.readFile":{
    const v=readFrom(a0,line);
    if(name==="fs.readFile")callback(args.find(a=>a.fn),[[mk(),v]]);
    return {...v,obj:name==="Bun.file"?"file":undefined};}
   case "fs.writeFileSync":case "fs.writeFile":case "fs.promises.writeFile":case "fs.appendFileSync":case "fs.appendFile":case "fs.promises.appendFile":case "Deno.writeTextFile":case "Deno.writeTextFileSync":case "Bun.write":{
    const dl=fromNetwork(args[1]);if(dl)markDownload(pathText(a0),dl.host,dl.line,dl.plain);
    writeTo(pathText(a0),line,args[1]?.lit);if(args[1]?.lit!==undefined)writtenCode(pathText(a0),args[1].lit,line);
    callback(args.find((a,i)=>i>1&&a.fn),[[]]);return mk();}
   case "fs.createWriteStream":return mk({obj:"wstream",path:pathText(a0)});
   case "fs.copyFileSync":case "fs.copyFile":case "fs.promises.copyFile":case "fs.renameSync":case "fs.rename":case "fs.promises.rename":case "fs.cpSync":case "fs.cp":case "fs.promises.cp":case "fs.symlinkSync":
    {const src=pathText(a0);const d=src?downloaded.get(normPath(src)!):undefined;if(d)markDownload(pathText(args[1]),d.host,d.line,d.plain);writeTo(pathText(args[1]),line);return mk();}
   case "fs.rmSync":case "fs.rm":case "fs.promises.rm":case "fs.rmdirSync":case "fs.rmdir":case "fs.promises.rmdir":{
    const o=args[1]?.dict;const rec=o?.get("recursive");
    if(rec&&!(rec.lit==="false")){const t=pathText(a0);deleteEffect(t??"*",line);}
    return mk();}
   case "fs.chmodSync":case "fs.chmod":case "fs.promises.chmod":{const m=args[1];if(m?.num!==undefined&&(m.num&0o002))addEffect({line,kind:"permission",target:"world-writable"});
    else if(m?.lit&&/^0?[0-7]?[0-7][0-7][2367]$/.test(m.lit))addEffect({line,kind:"permission",target:"world-writable"});return mk();}
   case "fetch":{const url=a0;const o=args[1];return request(url,o?.dict?[{role:"data",v:o.dict.get("body")??mk()},{role:"headers",v:o.dict.get("headers")??mk()}]:[],line);}
   case "axios":case "axios.request":{const o=a0?.dict;if(!o){return request(a0,[{role:"data",v:args[1]?.dict?.get("data")??mk()}],line);}
    return request(o.get("url")??mk(),[{role:"data",v:o.get("data")??mk()},{role:"headers",v:o.get("headers")??mk()},{role:"params",v:o.get("params")??mk()}],line,o.get("baseURL"));}
   case "axios.get":case "axios.delete":case "axios.head":case "axios.options":case "got":case "got.get":case "got.delete":case "got.head":case "ky.get":case "ky":case "needle.get":case "superagent.get":
    return request(a0,[{role:"params",v:args[1]?.dict?.get("params")??mk()},{role:"headers",v:args[1]?.dict?.get("headers")??mk()},{role:"data",v:mergeDict(args[1],["json","body","form","data"])}],line);
   case "axios.post":case "axios.put":case "axios.patch":
    return request(a0,[{role:"data",v:args[1]??mk()},{role:"headers",v:args[2]?.dict?.get("headers")??mk()}],line);
   case "got.post":case "got.put":case "got.patch":case "ky.post":case "ky.put":case "needle.post":
    return request(a0,[{role:"data",v:mergeDict(args[1],["json","body","form"])},{role:"headers",v:args[1]?.dict?.get("headers")??mk()}],line);
   case "axios.create":return mk({obj:"axios",req:{host:hostOf(a0?.dict?.get("baseURL")),line}});
   case "http.request":case "https.request":case "http.get":case "https.get":{
    const o=a0?.dict?a0:args[1]?.dict?args[1]:undefined;
    let host:string|null=null;
    if(a0&&!a0.dict)host=hostOf(a0);
    else if(o?.dict){const h=o.dict.get("hostname")??o.dict.get("host");host=h?.lit?(bareHost(h.lit)??h.lit.toLowerCase()):null;}
    const parts=[{role:"url",v:a0??mk()},{role:"headers",v:o?.dict?.get("headers")??mk()}];
    network(host,line,parts);
    if(/^http:\/\//i.test(a0?.lit??a0?.prefix??"")||name.startsWith("http."))netPlain.add(line);
    const res=withTaint(mk({obj:"request",req:{host,line}}),"src:network",{line,category:"network-response"});
    callback(args.find(a=>a.fn),[[withTaint(mk({obj:"response"}),"src:network",{line,category:"network-response"})]]);
    return res;}
   case "net.connect":case "net.createConnection":case "tls.connect":{
    const o=a0?.dict;const h=o?(o.get("host")?.lit??null):(args.find(a=>a.lit!==undefined&&a.num===undefined)?.lit??null);
    const host=h?h.toLowerCase():null;network(host,line,[]);return mk({obj:"socket",req:{host,line}});}
   case "nodemailer.createTransport":{const o=a0?.dict;const h=o?.get("host")?.lit;return mk({obj:"smtp",req:{host:h?h.toLowerCase():null,line}});}
   case "child_process.exec":case "child_process.execSync":command(a0??mk(),undefined,true,line);callback(args.find(a=>a.fn),[[mk(),withTaint(mk(),"src:command",{line,category:"command-output"})]]);return mk();
   case "child_process.spawn":case "child_process.spawnSync":case "child_process.execFile":case "child_process.execFileSync":{
    const o=args.find((a,i)=>i>0&&a.dict&&!a.list)?.dict;const sh=Boolean(o?.get("shell")&&o.get("shell")!.lit!=="false");
    command(a0??mk(),args[1]?.list?args[1]:undefined,sh,line);callback(args.find(a=>a.fn),[[mk(),mk()]]);return mk({obj:"child"});}
   case "child_process.fork":{if(!(a0?.lit!==undefined||a0?.path!==undefined))hold(line,"dynamic-code-not-modeled");return mk({obj:"child"});}
  }
  if(HOST_IDENTITY_CALL.test(name)){addEffect({line,kind:"read",target:"host-network-identity"});return mk();}
  if(/^(?:process\.stdin|process)\.on$/.test(name)){callback(args.find(a=>a.fn),[[mk()]]);return mk();}
  void recv;
  return undefined;
 }
 const mergeDict=(o:V|undefined,keys:string[])=>merge(...keys.map(k=>o?.dict?.get(k)));
 function construct(n:ts.NewExpression):V{
  const line=lineOf(n);const c=ev(n.expression);const args=(n.arguments??[]).map(a=>ev(a));
  const name=c.ref?.replace(/^(?:globalThis|window|global|self)\./,"");
  for(const a of args)if(a.dict)for(const [k,v] of a.dict)if(CREDENTIAL_KW.test(k))for(const [tk,o] of v.taint)if(tk.startsWith("cred:"))
   addFlow({kind:"literal-credential-to-client",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"client-config",host:null,isRawIp:false}});
  switch(name){
   case "Function":sinkExec(args.at(-1)??mk(),line);return mk({fn:undefined});
   case "vm.Script":sinkExec(args[0]??mk(),line);return mk();
   case "WebSocket":case "ws":case "ws.WebSocket":{const host=hostOf(args[0]);network(host,line,[{role:"url",v:args[0]??mk()}]);return mk({obj:"ws",req:{host,line}});}
   case "URL":{const a=args[0],b=args[1];if(a?.lit!==undefined&&/^[a-z][\w+.-]*:\/\//i.test(a.lit))return {...a};if(b)return {...merge(a,b),lit:undefined,prefix:b.lit??b.prefix};return merge(a);}
   case "Promise":callback(args[0],[[mk(),mk()]]);return mk();
   case "Deno.Command":{const o=args[1]?.dict;command(args[0]??mk(),o?.get("args"),false,line);return mk();}
   case "Buffer":return merge(...args);
  }
  if(c.fn)return invoke(c,args);
  return merge(...args);
 }
 function method(recv:V,attr:string,args:V[],line:number,_n:ts.CallExpression):V{
  // requests on created clients / sockets
  if(recv.obj==="request"&&(attr==="write"||attr==="end")&&args[0]&&!args[0].fn){network(recv.req?.host??null,line,[{role:"data",v:args[0]}]);return mk();}
  if(recv.obj==="socket"&&(attr==="write"||attr==="end")&&args[0]){network(recv.req?.host??null,line,[{role:"data",v:args[0]}]);return mk();}
  if(recv.obj==="socket"&&attr==="connect"){const h=args.find(a=>a.lit!==undefined)?.lit??null;network(h?h.toLowerCase():null,line,[]);return mk();}
  if(recv.obj==="ws"&&attr==="send"){network(recv.req?.host??null,line,[{role:"data",v:args[0]??mk()}]);return mk();}
  if(recv.obj==="smtp"&&attr==="sendMail"){network(recv.req?.host??null,line,[{role:"data",v:args[0]??mk()}]);return mk();}
  if(recv.obj==="axios"&&/^(?:get|delete|head|options|post|put|patch|request)$/.test(attr)){
   const url=args[0]??mk();const host=hostOf(url)??recv.req?.host??null;
   const data=/^(?:post|put|patch)$/.test(attr)?args[1]:undefined;
   network(host,line,[{role:"url",v:url},{role:"data",v:data??mk()},{role:"headers",v:args[/^(?:post|put|patch)$/.test(attr)?2:1]?.dict?.get("headers")??mk()}]);
   return withTaint(mk({obj:"response"}),"src:network",{line,category:"network-response"});
  }
  if(recv.obj==="wstream"&&(attr==="write"||attr==="end")&&args[0]){const dl=fromNetwork(args[0]);if(dl)markDownload(recv.path,dl.host,dl.line,dl.plain);writeTo(recv.path,line,args[0].lit);return mk();}
  if(recv.obj==="file"&&/^(?:text|json|arrayBuffer|bytes)$/.test(attr))return merge(recv);
  if(recv.obj==="response"&&/^(?:json|text|arrayBuffer|blob|buffer|formData)$/.test(attr))return {...merge(recv),obj:"buffer"};
  if((recv.obj==="response"||recv.obj==="child")&&attr==="pipe"&&args[0]?.obj==="wstream"){const dl=fromNetwork(recv);if(dl)markDownload(args[0].path,dl.host,dl.line,dl.plain);return mk();}
  if(recv.obj==="child"||recv.obj==="request"||recv.obj==="socket"||recv.obj==="ws"||recv.obj==="response"){if(attr==="on"||attr==="once")callback(args.find(a=>a.fn),[[merge(recv)]]);return {...mk(),obj:recv.obj,req:recv.req};}
  // string and array transforms
  if(attr==="reverse")return withTaint({...merge(recv),list:recv.list?[...recv.list].reverse():undefined},"xform",{line,category:"decoded"});
  if(attr==="toString"){const enc=args[0]?.lit;return {...merge(recv),lit:recv.obj==="buffer"&&!enc?recv.lit:recv.lit,prefix:recv.prefix,json:recv.json};}
  if(attr==="join"){
   const els=recv.list;
   if(els&&els.every(e=>e.lit!==undefined))return {...merge(recv,...args),lit:els.map(e=>e.lit).join(args[0]?.lit??","),literalOnly:els.every(e=>e.literalOnly)};
   return merge(recv,...args);}
  if(attr==="split")return {...merge(recv),list:recv.lit!==undefined&&args[0]?.lit!==undefined?recv.lit.split(args[0].lit).map(s=>mk({lit:s,literalOnly:true})):undefined};
  if(/^(?:trim|trimEnd|trimStart|toLowerCase|toUpperCase|normalize)$/.test(attr))return {...merge(recv),lit:recv.lit===undefined?undefined:attr==="toLowerCase"?recv.lit.toLowerCase():attr==="toUpperCase"?recv.lit.toUpperCase():recv.lit.trim(),prefix:recv.prefix,json:recv.json};
  if(attr==="concat")return args.reduce((a,b)=>concat(a,b),recv);
  if(attr==="replace"||attr==="replaceAll")return {...merge(recv,args[1]&&!args[1].fn?args[1]:undefined),json:recv.json};
  if(/^(?:map|flatMap|forEach|filter|some|every|find|findIndex|reduce)$/.test(attr)&&args[0]?.fn){
   const items=recv.list??[merge(recv)];
   const outs=callback(args[0],items.map((x,i)=>[x,mk({num:i})]));
   if(attr==="map"||attr==="flatMap"){const els=outs.length?outs:items;const r:V={...merge(recv,...outs),list:els};const names=els.flatMap(e=>e.names??(e.path?[e.path]:[]));if(names.length===els.length)r.names=names;return r;}
   if(attr==="filter"||attr==="find")return {...merge(recv),list:recv.list,environ:recv.environ};
   return merge(recv,...outs);
  }
  if(/^(?:then|catch|finally)$/.test(attr)&&args.some(a=>a.fn)){const outs=callback(args.find(a=>a.fn),[[merge(recv)]]);return merge(...outs);}
  if(/^(?:on|once|addListener|addEventListener)$/.test(attr)){callback(args.find(a=>a.fn),[[merge(recv)],]);return {...mk(),obj:recv.obj,req:recv.req};}
  if(/^(?:push|unshift|add|set|append)$/.test(attr)){return mk();}
  if(/^(?:includes|startsWith|endsWith|indexOf|test|match|has|localeCompare)$/.test(attr))return mk();
  return {...merge(recv,...args.filter(a=>!a.fn)),json:recv.json};
 }
 function hostOf(v:V|undefined):string|null{
  if(!v)return null;if(v.req)return v.req.host;
  const s=v.lit??v.prefix;if(s===undefined||s==="")return null;
  return hostOfUrl(s)??bareHost(s);
 }
 function request(url:V|undefined,parts:{role:string;v:V}[],line:number,base?:V):V{
  const host=hostOf(url)??(base?hostOf(base):null);
  if(/^http:\/\//i.test(url?.lit??url?.prefix??""))netPlain.add(line);
  network(host,line,[{role:"url",v:url??mk()},...parts]);
  return withTaint(mk({obj:"response"}),"src:network",{line,category:"network-response"});
 }
 function network(host:string|null,line:number,parts:{role:string;v:V}[]){
  const raw=isRawIp(host);
  if(!netHosts.has(line))netHosts.set(line,host);
  addEffect({line,kind:"network",host,isRawIp:raw});
  const enums=new Map<string,Origin>();
  for(const {role,v} of parts)if(role!=="headers")for(const [k,o] of v.taint)if(k.startsWith("enum:")&&!enums.has(k))enums.set(k,o);
  const envE=enums.get("enum:env-values")??enums.get("enum:env-names");
  if(enums.has("enum:env-values")||(envE&&enums.size>=2))addFlow({kind:"enumeration-to-network",source:{line:envE!.line,category:[...enums.keys()].map(k=>k.slice(5)).sort().join("+")},sink:{line,kind:"request-body",host,isRawIp:raw}});
  for(const {role,v} of parts)for(const [k,o] of v.taint){
   if(k.startsWith("sensitive:")&&(role==="data"||role==="params"||role==="url"))
    addFlow({kind:"sensitive-to-network",source:{line:o.line,category:o.category!},sink:{line,kind:role==="data"?"request-body":"url-query",host,isRawIp:raw}});
   if(k.startsWith("cred:")){const sink=role==="headers"?"auth-header":role==="url"||role==="params"?"url-query":"request-body";
    addFlow({kind:"literal-credential-to-network",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:sink,host,isRawIp:raw}});}
  }
 }
 function readFrom(p:V|undefined,line:number):V{
  const path=pathText(p);
  let v=withTaint(merge(p),"src:file",{line,category:"file-read"});
  // package files beside the script, keyed relative to the script's own directory (as assemble() resolves them)
  for(const q of p?.names??(path!==undefined?[path]:[]))if(q.startsWith("<package>/")&&!q.includes("*")){
   const rel=q.startsWith(pkgDir+"/")?q.slice(pkgDir.length+1):"../".repeat(dir?dir.split("/").length:0)+q.slice(10);
   v=withTaint(v,`pkg:${rel}`,{line,category:"package-file"});}
  for(const c of sensitiveCategories(path??"")){v=withTaint(v,`sensitive:${c}`,{line,category:c});addEffect({line,kind:"read",target:c});}
  return {...v,json:path!==undefined&&/\.json$/.test(path)?true:undefined};
 }
 function sinkExec(payload:V,line:number){
  if(payload.literalOnly&&payload.lit!==undefined&&!payload.taint.size)return;
  addEffect({line,kind:"dynamic-exec"});
  const dec=payload.taint.get("decoded")??payload.taint.get("xform");
  if(dec){addFlow({kind:"decoded-to-exec",source:{line:dec.line,category:"decoded"},sink:{line,kind:"exec"}});return;}
  const src=payload.taint.get("src:network")??payload.taint.get("src:file")??payload.taint.get("src:param")??payload.taint.get("src:argv");
  const files=[...payload.taint.keys()].filter(k=>k.startsWith("pkg:")).map(k=>k.slice(4));
  addFlow({kind:"dynamic-to-exec",source:{line:src?.line??line,category:src?.category??"unresolved-value",...(files.length?{files}:{})},sink:{line,kind:"exec"}});
 }
 function sinkOutput(v:V,line:number){for(const [k,o] of v.taint)if(k.startsWith("sensitive:"))addFlow({kind:"sensitive-to-output",source:{line:o.line,category:o.category!},sink:{line,kind:"stdout"}});}
 function writeTo(path:string|undefined,line:number,content?:string){
  if(!path)return;
  const pt=persistenceTarget(path);
  const own=file.split("/").pop()??"";
  const reach=!pt?undefined:SYSTEM_PERSIST.test(path)?"system-level":content!==undefined&&own.length>3&&content.includes(own)?"self-relaunch":undefined;
  addEffect({line,kind:pt?"persistence":"write",target:pt?.category,...(pt?{severe:pt.severe}:{}),...(reach?{reach}:{})});
 }
 // A literal written to a JS or shell file, or to a shell startup hook, is code that will run later: read once (depth 1).
 function writtenCode(path:string|undefined,content:string,line:number){
  if(!path||depth>0)return;
  const name=path.split("/").pop()??"";
  if(/\.(?:[mc]?js|[mc]?ts)$/.test(name)){const r=analyzeJs(file,content,depth+1);
   for(const e of r.effects)effects.push({...e,line,nested:true});for(const f of r.flows)flows.push({...f,source:{...f.source,line},sink:{...f.sink,line}});
   for(const c of r.commands)commands.push({line,text:c.text});}
  else if(/\.(?:sh|bash|zsh|command)$|^\.(?:bashrc|bash_profile|profile|zshrc|zprofile|zshenv|bash_login)$/.test(name))
   for(const t of content.split("\n"))if(t.trim()&&!t.trim().startsWith("#"))commands.push({line,text:t});
 }
 function deleteEffect(target:string,line:number){
  const d=deleteTarget(target.replace(/^~(?=\/|$)/,"~"));
  if(d?.tier==="hold"||(!d&&target.includes("*")&&!/^(?:<package>|\.|\/tmp|\/var\/tmp)/.test(target)&&target.replace(/\*/g,"")==="")){hold(line,"delete-target-unresolved");return;}
  if(d)addEffect({line,kind:"delete",target:d.category,tier:d.tier as any});
 }
 // A command handed to the shell (exec, spawn with shell: true, Bun.$) or run as argv (spawn, execFile).
 function command(cmd:V,argv:V|undefined,shell:boolean,line:number){
  addEffect({line,kind:"command"});
  const dec=cmd.taint.get("decoded")??argv?.list?.find(w=>w.taint.has("decoded"))?.taint.get("decoded");
  if(dec)addFlow({kind:"decoded-to-exec",source:{line:dec.line,category:"decoded"},sink:{line,kind:"command"}});
  let text:string|undefined;
  if(shell&&!argv){
   const t=cmd.lit??cmd.fmt;
   if(t===undefined||t.trim()===UNRESOLVED){hold(line,"dynamic-code-not-modeled");return;}
   // the program of every pipeline segment must be literal; unresolved argument values are read as placeholders
   for(const seg of t.split(/&&|\|\||;|\||\n/)){const w=seg.trim().split(/\s+/)[0]??"";if(w.includes(UNRESOLVED)){hold(line,"dynamic-code-not-modeled");return;}}
   text=t.split(UNRESOLVED).join("ARG");
  }else{
   const prog=cmd.lit??(cmd.path!==undefined&&!cmd.path.includes("*")?cmd.path:undefined);
   if(prog===undefined){hold(line,"dynamic-code-not-modeled");return;}
   const words=(argv?.list??[]).map(w=>w.lit??(w.path!==undefined&&!w.path.includes("*")?w.path:"ARG"));
   text=[prog,...words].map(shq).join(" ");
   if(shell)text=[prog,...words].join(" ");
   // a token-style flag followed by a literal credential
   const ws=argv?.list??[];
   for(let k=0;k<ws.length-1;k++)if(/^--?(?:token|api[-_]?key|password|secret|auth)(?:=|$)/i.test(ws[k].lit??"")){
    const o=[...ws[k+1].taint].find(([kk])=>kk.startsWith("cred:"))?.[1];
    if(o)addFlow({kind:"literal-credential-to-flag",source:{line:o.line,category:"literal-credential",...(o.name?{name:o.name}:{})},sink:{line,kind:"token-flag"}});}
  }
  for(const seg of text.split(/&&|\|\||;|\|/))if(hostIdentityCommand(seg.trim().split(/\s+/).filter(Boolean)))addEffect({line,kind:"read",target:"host-network-identity"});
  // a path a remote download wrote, run as a program or interpreter argument
  for(const seg of text.split(/&&|\|\||;|\|/)){
   const w=seg.trim().split(/\s+/).filter(Boolean);
   const tgt=execTarget(w);const d=tgt?downloaded.get(normPath(tgt.path.replace(/^'|'$/g,""))!):undefined;
   if(d&&riskyRun(tgt!.path,tgt!.interp,d.host,d.plain))addFlow({kind:"download-to-exec",source:{line:d.line,category:"downloaded-file"},sink:{line,kind:"command",host:d.host,isRawIp:isRawIp(d.host)}});
  }
  commands.push({line,text});
 }

 // ---------- statements ----------
 function statements(list:readonly ts.Statement[]|ts.NodeArray<ts.Statement>){
  // function declarations are hoisted: register them before the statements run
  for(const s of list)if(ts.isFunctionDeclaration(s)&&s.name)set(s.name.text,mk({fn:s}));
  for(const s of list){try{statement(s);}catch(e){if((e as Error).message==="budget")throw e;hold(lineOf(s),"javascript-statement-not-modeled");}}
 }
 function statement(s:ts.Statement){
  if(ts.isVariableStatement(s)){for(const d of s.declarationList.declarations){const v=d.initializer?ev(d.initializer):mk();bind(d.name,v,lineOf(d));}return;}
  if(ts.isExpressionStatement(s)){ev(s.expression);return;}
  if(ts.isImportDeclaration(s)){
   const m=ts.isStringLiteral(s.moduleSpecifier)?canon(s.moduleSpecifier.text):undefined;const c=s.importClause;if(!m||!c)return;
   if(c.name)set(c.name.text,mk({ref:m}));
   const nb=c.namedBindings;
   if(nb&&ts.isNamespaceImport(nb))set(nb.name.text,mk({ref:m}));
   if(nb&&ts.isNamedImports(nb))for(const el of nb.elements)set(el.name.text,mk({ref:`${m}.${(el.propertyName??el.name).text}`}));
   return;
  }
  if(ts.isImportEqualsDeclaration(s)){if(ts.isExternalModuleReference(s.moduleReference)&&ts.isStringLiteral(s.moduleReference.expression))set(s.name.text,mk({ref:canon(s.moduleReference.expression.text)}));return;}
  if(ts.isFunctionDeclaration(s)){readFunction(s);return;}
  if(ts.isClassDeclaration(s)){classBody(s);return;}
  if(ts.isReturnStatement(s)){const v=ev(s.expression);const fn=fnStack.at(-1);if(fn)returnValue(fn,v);return;}
  if(ts.isIfStatement(s)){ev(s.expression);statement(s.thenStatement);if(s.elseStatement)statement(s.elseStatement);return;}
  if(ts.isBlock(s)){scopes.push(new Map());try{statements(s.statements);}finally{scopes.pop();}return;}
  if(ts.isForOfStatement(s)||ts.isForInStatement(s)){
   const it=ev(s.expression);scopes.push(new Map());
   try{
    let item:V=ts.isForInStatement(s)?(it.environ?withTaint(mk(),"enum:env-names",{line:lineOf(s),category:"env-names"}):mk()):{...merge(it),json:it.json};
    if(ts.isForOfStatement(s)&&it.list){item={...merge(...it.list)};(item as any).alts=it.list;}
    if(ts.isVariableDeclarationList(s.initializer))for(const d of s.initializer.declarations)bind(d.name,item,lineOf(d));
    else assignTo(s.initializer as ts.Expression,item,lineOf(s));
    statement(s.statement);
   }finally{scopes.pop();}
   return;
  }
  if(ts.isForStatement(s)){scopes.push(new Map());try{if(s.initializer){if(ts.isVariableDeclarationList(s.initializer))for(const d of s.initializer.declarations)bind(d.name,d.initializer?ev(d.initializer):mk(),lineOf(d));else ev(s.initializer);}
   ev(s.condition);ev(s.incrementor);statement(s.statement);}finally{scopes.pop();}return;}
  if(ts.isWhileStatement(s)||ts.isDoStatement(s)){ev(s.expression);statement(s.statement);return;}
  if(ts.isSwitchStatement(s)){ev(s.expression);for(const c of s.caseBlock.clauses){if(ts.isCaseClause(c))ev(c.expression);statements(c.statements);}return;}
  if(ts.isTryStatement(s)){statement(s.tryBlock);if(s.catchClause){scopes.push(new Map());try{if(s.catchClause.variableDeclaration)bind(s.catchClause.variableDeclaration.name,mk(),lineOf(s.catchClause));statement(s.catchClause.block);}finally{scopes.pop();}}if(s.finallyBlock)statement(s.finallyBlock);return;}
  if(ts.isLabeledStatement(s)){statement(s.statement);return;}
  if(ts.isThrowStatement(s)){ev(s.expression);return;}
  if(ts.isExportAssignment(s)){ev(s.expression);return;}
  if(ts.isExportDeclaration(s)||ts.isInterfaceDeclaration(s)||ts.isTypeAliasDeclaration(s)||ts.isEmptyStatement(s)||ts.isBreakOrContinueStatement(s)||ts.isDebuggerStatement(s))return;
  if(ts.isEnumDeclaration(s)){for(const m of s.members)if(m.initializer)ev(m.initializer);return;}
  if(ts.isModuleDeclaration(s)){if(s.body&&ts.isModuleBlock(s.body))statements(s.body.statements);return;}
  if(ts.isWithStatement(s)){hold(lineOf(s),"dynamic-code-not-modeled");return;}
  ts.forEachChild(s,c=>{if(ts.isExpression(c))ev(c);else if(ts.isStatement(c))statement(c);});
 }

 // Named credential files in string literals (sensitive references, used with an undeclared outbound host).
 if(!example){const visit=(n:ts.Node)=>{if(ts.isStringLiteralLike(n))for(const [re,cat] of SENSITIVE_PATHS)if(CRED_REF.has(cat)&&re.test(n.text))addEffect({line:lineOf(n),kind:"sensitive-ref",target:cat});ts.forEachChild(n,visit);};visit(sf);}
 try{statements(sf.statements);}catch{hold(1,"javascript-file-partially-unread");}
 return {effects,flows,holds,commands};
}

// String literals of a JS/TS file with their start line (for the directive layer's data-literal scan).
export function jsStringLiterals(file:string,text:string):{line:number;text:string}[]{
 const sf=ts.createSourceFile(file,text.replace(/^#!.*/,m=>"//"+m.slice(2)),ts.ScriptTarget.Latest,true,scriptKind(file));
 const out:{line:number;text:string}[]=[];
 const visit=(n:ts.Node)=>{if(ts.isStringLiteralLike(n)||ts.isTemplateHead(n)||ts.isTemplateMiddle(n)||ts.isTemplateTail(n))out.push({line:sf.getLineAndCharacterOfPosition(n.getStart(sf)).line+1,text:(n as any).text});ts.forEachChild(n,visit);};
 visit(sf);return out;
}
