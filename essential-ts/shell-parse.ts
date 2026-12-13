// Tokenizer and grammar for shell code blocks read as inert text. Nothing is
// expanded, evaluated or executed. Constructs outside the grammar become
// explicit problems with a line and a reason, never silent omissions.
// rules/8: compound commands (if/while/until/for/select/case, { } groups, ( ) subshells, function definitions,
// (( )) arithmetic) are walked, so every command inside them is read like a top-level command. Arrays, [[ ]] tests,
// quote-aware $( ), process substitution and heredoc bodies are tokenized. The commands inside $( ), <( ), >( ) and
// backticks are parsed too (captured chains). A construct left open or closed out of order is a problem.
export type Word={value:string;raw:string;line:number;quoted:boolean;subst:boolean;variable:boolean;arith?:boolean;substs?:{text:string;line:number}[]};
export type Redirect={op:string;fd?:string;target?:Word;line:number;heredoc?:boolean;body?:{text:string;line:number;quoted:boolean};bodyRead?:boolean};
export type Simple={assignments:Word[];words:Word[];redirects:Redirect[];line:number;trailing?:string};
export type Chain={parts:{connector?:"&&"|"||";pipeline:Simple[]}[];line:number;comment?:{text:string;line:number};commentReset:boolean;captured?:boolean};
export type Problem={line:number;reason:string};
type Tok={t:"word";w:Word}|{t:"op";op:string;line:number;fd?:string;hd?:Redirect["body"]}|{t:"nl";line:number}|{t:"comment";text:string;line:number};

const placeholder=/^<[A-Za-z_][^<>\s]{0,60}>/;
const assignment=/^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=/;
const arrayStart=/^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=$/;
const reserved=new Set(["if","then","elif","else","fi","for","while","until","do","done","case","esac","function","select","{","}","!","coproc"]);
const shellPrograms=/^(?:ba|z|da|k)?sh$/;

// Index just past the ")" matching the "(" at j, skipping quotes, comments, backticks and heredoc bodies; -1 if none.
export function scanParen(text:string,j:number):number{
 let depth=0,k=j;const hd:string[]=[];
 while(k<text.length){
  const c=text[k];
  if(c==="\\"){k+=2;continue;}
  if(c==="'"){const e=text.indexOf("'",k+1);if(e<0)return -1;k=e+1;continue;}
  if(c==="\""){const e=scanDq(text,k);if(e<0)return -1;k=e;continue;}
  if(c==="`"){const e=text.indexOf("`",k+1);if(e<0)return -1;k=e+1;continue;}
  if(c==="#"&&(k===0||/[\s;(|&]/.test(text[k-1]))){const e=text.indexOf("\n",k);k=e<0?text.length:e;continue;}
  if(c==="<"&&text[k+1]==="<"&&text[k+2]!=="<"){const m=/^<<-?\s*(['"]?)([A-Za-z_][\w-]*)\1/.exec(text.slice(k));if(m){hd.push(m[2]);k+=m[0].length;continue;}}
  if(c==="\n"&&hd.length){
   k++;
   while(hd.length&&k<text.length){const e=text.indexOf("\n",k);const l=e<0?text.slice(k):text.slice(k,e);k=e<0?text.length:e+1;if(l.trim()===hd[0])hd.shift();}
   continue;
  }
  if(c==="("){depth++;k++;continue;}
  if(c===")"){depth--;k++;if(depth===0)return k;continue;}
  k++;
 }
 return -1;
}
// Index just past the closing quote of the double-quoted string at k; nested $( ) and backticks are skipped whole.
function scanDq(text:string,k:number):number{
 let j=k+1;
 while(j<text.length){
  const c=text[j];
  if(c==="\\"){j+=2;continue;}
  if(c==="\"")return j+1;
  if(c==="$"&&text[j+1]==="("){const e=scanParen(text,j+1);if(e<0)return -1;j=e;continue;}
  if(c==="`"){const e=text.indexOf("`",j+1);if(e<0)return -1;j=e+1;continue;}
  j++;
 }
 return -1;
}
// The command substitutions ($( ), <( ), >( ), backticks) in a word's raw text, with the line each starts on.
// $(( )) is arithmetic, not a command. Single-quoted text has none.
function findSubsts(raw:string,line0:number):{text:string;line:number}[]{
 const out:{text:string;line:number}[]=[];
 const lineAt=(k:number)=>line0+(raw.slice(0,k).match(/\n/g)?.length??0);
 const walk=(from:number,to:number,dq:boolean)=>{
  let k=from;
  while(k<to){
   const c=raw[k];
   if(c==="\\"){k+=2;continue;}
   if(c==="'"&&!dq){const e=raw.indexOf("'",k+1);k=e<0?to:e+1;continue;}
   if(c==="\""&&!dq){const e=scanDq(raw,k);if(e<0)return;walk(k+1,e-1,true);k=e;continue;}
   if((c==="$"||(!dq&&(c==="<"||c===">")))&&raw[k+1]==="("){
    const e=scanParen(raw,k+1);if(e<0)return;
    const inner=raw.slice(k+2,e-1);
    if(!(c==="$"&&inner.startsWith("(")))out.push({text:inner,line:lineAt(k)});
    k=e;continue;
   }
   if(c==="`"){const e=raw.indexOf("`",k+1);if(e<0)return;out.push({text:raw.slice(k+1,e),line:lineAt(k)});k=e+1;continue;}
   k++;
  }
 };
 walk(0,raw.length,false);
 return out;
}

function lex(text:string,firstLine:number,problems:Problem[]):Tok[]{
 const toks:Tok[]=[];
 let i=0,line=firstLine;
 const pending:{delim:string;quoted:boolean;tok:{hd?:Redirect["body"]}}[]=[];
 let cur:Word|undefined;
 let test=false; // inside [[ ]]: ( ) < > | && || are words of the test
 const start=()=>{if(!cur)cur={value:"",raw:"",line,quoted:false,subst:false,variable:false};return cur;};
 const end=()=>{
  if(!cur)return;
  if(!cur.quoted&&cur.raw==="[[")test=true;else if(!cur.quoted&&cur.raw==="]]")test=false;
  if(cur.subst||/[`(]/.test(cur.raw)){const s=findSubsts(cur.raw,cur.line);if(s.length)cur.substs=s;}
  toks.push({t:"word",w:cur});cur=undefined;
 };
 const count=(s:string)=>{line+=s.match(/\n/g)?.length??0;};
 // A statement may begin here: (( is then an arithmetic command, not two subshells.
 const statementStart=()=>{
  if(cur)return false;
  const t=toks[toks.length-1];
  if(!t||t.t==="nl")return true;
  if(t.t==="op")return /^(?:;|&&|\|\||\||&|\(|;;)$/.test(t.op);
  return t.t==="word"&&!t.w.quoted&&/^(?:then|do|else|if|elif|while|until|!|\{|for)$/.test(t.w.raw);
 };
 while(i<text.length){
  const c=text[i];
  if(c==="\\"&&text[i+1]==="\n"){
   i+=2;line++;
   if(i>=text.length||!text.slice(i).trim()){problems.push({line:line-1,reason:"continuation-runs-off-block"});return [];}
   continue;
  }
  if(c==="\\"&&i===text.length-1){problems.push({line,reason:"continuation-runs-off-block"});return [];}
  if(c==="\\"){const w=start();w.value+=text[i+1];w.raw+=text.slice(i,i+2);i+=2;continue;}
  if(c==="\n"){
   end();toks.push({t:"nl",line});i++;line++;
   // Heredoc bodies follow the line that opened them, in order.
   while(pending.length){
    const p=pending.shift()!;const from=line;const body:string[]=[];let closed=false;
    while(i<text.length){
     const e=text.indexOf("\n",i);const l=(e<0?text.slice(i):text.slice(i,e));
     i=e<0?text.length:e+1;line++;
     if(l.trim()===p.delim){closed=true;break;}
     body.push(l);
    }
    p.tok.hd={text:body.join("\n"),line:from,quoted:p.quoted};
    if(!closed)problems.push({line:from,reason:"heredoc-not-modeled"});
   }
   continue;
  }
  if(c===" "||c==="\t"){end();i++;continue;}
  if(c==="#"&&!cur){
   const e=text.indexOf("\n",i);const body=e<0?text.slice(i):text.slice(i,e);
   toks.push({t:"comment",text:body,line});i+=body.length;continue;
  }
  if(c==="'"||c==="\""){
   const w=start(),q=c,from=line;
   const e=q==="'"?(text.indexOf("'",i+1)<0?-1:text.indexOf("'",i+1)+1):scanDq(text,i);
   if(e<0){problems.push({line:from,reason:"unbalanced-quote"});return [];}
   const inner=text.slice(i+1,e-1);
   if(q==="\""){
    if(/\$\(|`/.test(inner))w.subst=true;
    if(/\$[A-Za-z_{]/.test(inner))w.variable=true;
    w.value+=inner.replace(/\\(.)/gs,"$1");
   }else w.value+=inner;
   count(inner);w.raw+=text.slice(i,e);w.quoted=true;i=e;continue;
  }
  // Arithmetic command (( ... )) at the start of a statement, or the header of for (( ... )).
  if(c==="("&&text[i+1]==="("&&statementStart()){
   const e=scanParen(text,i);
   if(e<0){problems.push({line,reason:"unbalanced-quote"});return [];}
   const s=text.slice(i,e);const w=start();w.value=s;w.raw=s;w.arith=true;
   if(/\$\(|`/.test(s))w.subst=true;if(/\$[A-Za-z_{]/.test(s))w.variable=true;
   count(s);i=e;end();continue;
  }
  // Array value: NAME=( ... ) and NAME+=( ... ), possibly over several lines.
  if(c==="("&&cur&&!cur.quoted&&arrayStart.test(cur.raw)){
   const e=scanParen(text,i);
   if(e<0){problems.push({line,reason:"unbalanced-quote"});return [];}
   const s=text.slice(i,e);cur.value+=s;cur.raw+=s;
   if(/\$\(|`|[<>]\(/.test(s))cur.subst=true;if(/\$[A-Za-z_{]/.test(s))cur.variable=true;
   count(s);i=e;continue;
  }
  if(c==="$"&&text[i+1]==="("){
   const w=start();const from=line;const e=scanParen(text,i+1);
   if(e<0){problems.push({line:from,reason:"unbalanced-quote"});return [];}
   const s=text.slice(i,e);w.subst=true;w.value+=s;w.raw+=s;count(s);i=e;continue;
  }
  // Process substitution <( ... ) / >( ... ) is one word.
  if((c==="<"||c===">")&&text[i+1]==="("&&!test){
   const w=start();const from=line;const e=scanParen(text,i+1);
   if(e<0){problems.push({line:from,reason:"unbalanced-quote"});return [];}
   const s=text.slice(i,e);w.subst=true;w.value+=s;w.raw+=s;count(s);i=e;continue;
  }
  if(c==="`"){
   const w=start();const from=line;const e=text.indexOf("`",i+1);
   if(e<0){problems.push({line:from,reason:"unbalanced-quote"});return [];}
   const s=text.slice(i,e+1);w.subst=true;w.value+=s;w.raw+=s;count(s);i=e+1;continue;
  }
  if(c==="$"&&/[A-Za-z_{@*#?$0-9]/.test(text[i+1]??"")){
   const w=start();w.variable=true;
   if(text[i+1]==="{"){const e=text.indexOf("}",i);const s=e<0?text.slice(i):text.slice(i,e+1);w.value+=s;w.raw+=s;i+=s.length;continue;}
   const m=/^\$(?:[A-Za-z_][A-Za-z0-9_]*|[@*#?$0-9])/.exec(text.slice(i))!;w.value+=m[0];w.raw+=m[0];i+=m[0].length;continue;
  }
  if(c==="<"&&!test){
   const m=placeholder.exec(text.slice(i));
   if(m){const w=start();w.value+=m[0];w.raw+=m[0];i+=m[0].length;continue;}
  }
  // Operators; a word of digits directly before a redirection is its file descriptor. Inside [[ ]] there are none
  // (except ; that ends a statement after ]]).
  const op=test&&c!==";"?undefined:/^(?:&&|\|\||;;&|;;|;&|<<<|<<-|<<|>>|&>|>&|<&|>\||[|&;()<>])/.exec(text.slice(i,i+3))?.[0];
  if(op){
   let fd:string|undefined;
   if(cur&&/^\d$/.test(cur.raw)&&/^[<>]/.test(op)){fd=cur.raw;cur=undefined;}
   end();
   const tok:{t:"op";op:string;line:number;fd?:string;hd?:Redirect["body"]}={t:"op",op:op===";;&"||op===";&"?";;":op,line,...(fd?{fd}:{})};
   toks.push(tok);i+=op.length;
   if(op==="<<"||op==="<<-"){
    while(text[i]===" "||text[i]==="\t")i++;
    const m=/^(['"]?)([A-Za-z_][\w-]*)\1/.exec(text.slice(i));
    if(m){pending.push({delim:m[2],quoted:Boolean(m[1]),tok});i+=m[0].length;}
   }
   continue;
  }
  const w=start();w.value+=c;w.raw+=c;i++;
 }
 end();
 if(pending.length)problems.push({line,reason:"heredoc-not-modeled"});
 return toks;
}

type Frame={k:"if"|"loop"|"case"|"group"|"sub";line:number;phase?:"pat"|"body"};
const redirectOp=/^(?:<<<|<<-|<<|>>|&>|>&|<&|>\||<|>)$/;

// Parses one block into and-or chains of pipelines of simple commands, walking compound commands.
export function parseShell(body:{line:number;text:string}[],depth=0):{chains:Chain[];problems:Problem[]}{
 const problems:Problem[]=[];
 if(!body.length)return {chains:[],problems};
 const toks=lex(body.map(b=>b.text).join("\n"),body[0].line,problems);
 const chains:Chain[]=[];
 const stack:Frame[]=[];
 let i=0,comment:{text:string;line:number}|undefined,lastNl=-1,blank=false;
 const top=()=>stack[stack.length-1];
 const word=(k:number,raw?:string)=>{const t=toks[k];return t?.t==="word"&&!t.w.quoted&&(raw===undefined||t.w.raw===raw)?t.w:undefined;};
 const isOp=(k:number,o:string)=>{const t=toks[k];return t?.t==="op"&&t.op===o;};
 const lineOf=(t:Tok|undefined)=>t?(t.t==="word"?t.w.line:t.line):0;
 const fail=(line:number)=>{problems.push({line,reason:"shell-construct-not-supported"});while(i<toks.length&&toks[i].t!=="nl")i++;};
 const colon=(line:number):Word=>({value:":",raw:":",line,quoted:false,subst:false,variable:false});
 const single=(s:Simple,captured=false)=>{chains.push({parts:[{pipeline:[s]}],line:s.line,commentReset:false,...(captured?{captured}:{})});};
 const readRedirect=(simple:Simple)=>{
  const t=toks[i] as {t:"op";op:string;line:number;fd?:string;hd?:Redirect["body"]};
  const target=toks[i+1]?.t==="word"?(toks[i+1] as {t:"word";w:Word}).w:undefined;
  const heredoc=t.op==="<<"||t.op==="<<-";
  simple.redirects.push({op:t.op,line:t.line,...(t.fd?{fd:t.fd}:{}),...(target&&!heredoc?{target}:{}),...(heredoc?{heredoc:true,...(t.hd?{body:t.hd}:{})}:{})});
  if(!simple.line)simple.line=t.line;
  i+=target?2:1;
 };
 // Redirects, a pipe or && / || after a compound command.
 const trail=()=>{
  const simple:Simple={assignments:[],words:[],redirects:[],line:0};
  while(toks[i]?.t==="op"&&redirectOp.test((toks[i] as {op:string}).op))readRedirect(simple);
  if(simple.redirects.length)single(simple);
  if(isOp(i,"|")||isOp(i,"&&")||isOp(i,"||")){i++;while(toks[i]?.t==="nl")i++;}
 };
 while(i<toks.length){
  const k=toks[i];
  if(k.t==="nl"){
   blank=lastNl===i-1;lastNl=i;i++;
   if(blank)comment=undefined;
   continue;
  }
  if(k.t==="comment"){comment={text:k.text,line:k.line};i++;continue;}
  const f=top();
  // case: a pattern list closed by ")" (an optional "(" before it), or esac.
  if(f?.k==="case"&&f.phase==="pat"){
   if(word(i,"esac")){stack.pop();i++;trail();continue;}
   let j=i,ok=false;if(isOp(j,"("))j++;
   while(j<toks.length){const t=toks[j];if(t.t==="op"&&t.op===")"){ok=true;j++;break;}if(t.t==="word"||(t.t==="op"&&t.op==="|")){j++;continue;}break;}
   if(!ok){fail(lineOf(k));continue;}
   i=j;f.phase="body";continue;
  }
  if(k.t==="op"&&(k.op===";"||k.op==="&")){i++;continue;}
  if(k.t==="op"&&k.op===";;"){if(f?.k==="case"){f.phase="pat";i++;continue;}fail(k.line);continue;}
  if(k.t==="op"&&k.op==="("){stack.push({k:"sub",line:k.line});i++;continue;}
  if(k.t==="op"&&k.op===")"){if(f?.k==="sub"){stack.pop();i++;trail();continue;}fail(k.line);continue;}
  if(k.t==="word"&&!k.w.quoted){
   const r=k.w.raw,line=k.w.line;
   if(k.w.arith){
    // (( ... )) is inert arithmetic; a command substitution inside it is kept as a command word (soft hold).
    if(k.w.subst)single({assignments:[],words:[colon(line),k.w],redirects:[],line});
    i++;trail();continue;
   }
   if(r==="!"){i++;continue;}
   if(r==="if"||r==="while"||r==="until"){stack.push({k:r==="if"?"if":"loop",line});i++;continue;}
   if(r==="then"||r==="elif"||r==="else"){if(f?.k!=="if"){fail(line);continue;}i++;continue;}
   if(r==="do"){if(f?.k!=="loop"){fail(line);continue;}i++;continue;}
   if(r==="fi"){if(f?.k!=="if"){fail(line);continue;}stack.pop();i++;trail();continue;}
   if(r==="done"){if(f?.k!=="loop"){fail(line);continue;}stack.pop();i++;trail();continue;}
   if(r==="esac"){if(f?.k!=="case"){fail(line);continue;}stack.pop();i++;trail();continue;}
   if(r==="{"){stack.push({k:"group",line});i++;continue;}
   if(r==="}"){if(f?.k!=="group"){fail(line);continue;}stack.pop();i++;trail();continue;}
   if(r==="for"||r==="select"){
    i++;stack.push({k:"loop",line});
    if((toks[i] as {w?:Word})?.w?.arith){i++;continue;}
    const name=word(i);if(!name||!/^[A-Za-z_]\w*$/.test(name.raw)){fail(line);continue;}
    i++;const items:Word[]=[];
    if(word(i,"in")){i++;while(toks[i]?.t==="word"){items.push((toks[i] as {w:Word}).w);i++;}}
    // The loop variable takes each listed word in turn: one assignment per word (none listed: one empty assignment).
    const one=(w?:Word):Word=>({value:`${name.raw}=${w?.value??""}`,raw:`${name.raw}=${w?.raw??""}`,line:name.line,quoted:false,
     subst:Boolean(w?.subst),variable:Boolean(w?.variable),...(w?.substs?{substs:w.substs}:{})});
    single({assignments:items.length?items.map(one):[one()],words:[],redirects:[],line:name.line});
    continue;
   }
   if(r==="case"){
    const subj=toks[i+1];
    if(subj?.t!=="word"||!word(i+2,"in")){fail(line);continue;}
    if(subj.w.subst)single({assignments:[],words:[colon(line),subj.w],redirects:[],line});
    stack.push({k:"case",line,phase:"pat"});i+=3;continue;
   }
   if(r==="function"){const n=word(i+1);if(!n){fail(line);continue;}i+=2;if(isOp(i,"(")&&isOp(i+1,")"))i+=2;continue;}
   if(/^[A-Za-z_][\w.:-]*$/.test(r)&&isOp(i+1,"(")&&isOp(i+2,")")){i+=3;continue;}
   if(r==="coproc"||r==="in"){fail(line);continue;}
  }
  // One statement: simple commands joined by | and chained by && or ||.
  const chain:Chain={parts:[],line:0,...(comment?{comment}:{}),commentReset:false};
  const from=i;
  let connector:"&&"|"||"|undefined,pipeline:Simple[]=[],failed=false;
  for(;;){
   const simple:Simple={assignments:[],words:[],redirects:[],line:0};
   while(i<toks.length){
    const t=toks[i];
    if(t.t==="word"){
     // A reserved word or (( )) in command position starts a compound command: the statement ends here.
     if(!simple.words.length&&!simple.assignments.length&&!t.w.quoted&&(reserved.has(t.w.raw)||t.w.arith))break;
     if(!simple.words.length&&assignment.test(t.w.raw))simple.assignments.push(t.w);
     else simple.words.push(t.w);
     if(!simple.line)simple.line=t.w.line;
     i++;continue;
    }
    if(t.t==="op"&&redirectOp.test(t.op)){readRedirect(simple);continue;}
    if(t.t==="op"&&t.op==="("&&!simple.words.length&&!simple.assignments.length)break;
    if(t.t==="op"&&t.op===")"&&stack.some(s=>s.k==="sub"))break;
    if(t.t==="op"&&t.op===";;"&&stack.some(s=>s.k==="case"))break;
    if(t.t==="op"&&(t.op==="("||t.op===")"||t.op===";;")){problems.push({line:t.line,reason:"shell-construct-not-supported"});failed=true;break;}
    break;
   }
   if(failed){while(i<toks.length&&toks[i].t!=="nl")i++;break;}
   if(toks[i]?.t==="comment"&&simple.line&&(toks[i] as {line:number}).line===simple.line){simple.trailing=(toks[i] as {text:string}).text;i++;}
   if(simple.line)pipeline.push(simple);
   const t=toks[i];
   if(t?.t==="op"&&t.op==="|"&&simple.line){i++;while(toks[i]?.t==="nl")i++;continue;}
   if(pipeline.length){chain.parts.push({...(connector?{connector}:{}),pipeline});if(!chain.line)chain.line=pipeline[0].line;}
   pipeline=[];
   if(t?.t==="op"&&(t.op==="&&"||t.op==="||")&&chain.parts.length){connector=t.op;i++;while(toks[i]?.t==="nl")i++;continue;}
   break;
  }
  if(!failed&&chain.parts.length)chains.push(chain);
  if(chain.parts.length)comment=chain.comment;
  if(!failed&&i===from){fail(lineOf(toks[i]));continue;}
 }
 for(const f of stack)problems.push({line:f.line,reason:"shell-construct-not-supported"});
 // Commands inside substitutions, and shell programs fed by a heredoc, are read as commands of this block.
 if(depth<4){
  const nested=(text:string,line:number,captured:boolean)=>{
   const r=parseShell(text.split("\n").map((t,k)=>({line:line+k,text:t})),depth+1);
   problems.push(...r.problems);
   for(const c of r.chains)chains.push(captured?{...c,captured:true}:c);
  };
  for(const ch of [...chains])for(const part of ch.parts)for(const s of part.pipeline){
   for(const w of [...s.assignments,...s.words,...s.redirects.map(r=>r.target).filter((x):x is Word=>Boolean(x))])
    for(const sub of w.substs??[])nested(sub.text,sub.line,true);
   const prog=s.words[0];
   const hd=s.redirects.find(r=>r.body);
   if(hd&&prog&&shellPrograms.test(prog.value.replace(/^.*\//,""))&&!s.words.slice(1).some(w=>!/^-/.test(w.value))){hd.bodyRead=true;nested(hd.body!.text,hd.body!.line,false);}
  }
 }
 // A heredoc is data unless a shell reads it as its program (above); the shell layer reads interpreter programs.
 for(const ch of chains)for(const part of ch.parts)for(const s of part.pipeline)for(const r of s.redirects)
  if(r.heredoc&&!r.bodyRead&&!(r.body&&s.words[0]&&/^(?:python[\d.]*|node|ruby|perl|php|deno|bun)$/.test(s.words[0].value.replace(/^.*\//,""))))problems.push({line:r.line,reason:"heredoc-not-modeled"});
 return {chains,problems};
}
