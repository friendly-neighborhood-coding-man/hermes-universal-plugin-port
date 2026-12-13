export type Guard = "validated";
export type PortFact = {direction:"in"|"out";value:string;line:number;from?:string;guard?:Guard};
export type ActionFact = {id:string;name:string;aliases:string[];line:number;block?:number;ports:PortFact[]};
export type PortSection = {title:string;parent?:string;line:number;role:string;example:boolean;rows:{line:number;text:string;raw?:string;kind:string}[];
  fences?:{line:number;lang:string;intro:string;introLine?:number;body:{line:number;text:string}[]}[]};
type BindEdge={from:string;to:string;value:string;lines:number[];guard?:Guard};
export function bindPorts(facts:ActionFact[]){
  const edges:BindEdge[]=[],unknown:{line:number;reason:string}[]=[];
  for(const target of facts){
    for(const input of target.ports.filter(p=>p.direction==="in")){
      const matches=facts.flatMap(src=>{
        if(src.line>=target.line||src.block!==target.block||
           (input.from&&src.name!==input.from&&!src.aliases.includes(input.from)))return [];
        return src.ports.filter(p=>p.direction==="out"&&p.value===input.value&&p.guard===input.guard)
          .map(p=>({src,p}));
      });
      if(matches.length!==1){
        unknown.push({line:input.line,reason:matches.length?"multiple-providers-for-value":"value-provider-not-established"});
        continue;
      }
      const {src,p}=matches[0];
      edges.push({from:src.id,to:target.id,value:input.value,
        lines:[...new Set([src.line,p.line,input.line])].sort((a,b)=>a-b),...(input.guard?{guard:input.guard}:{})});
    }
  }
  return {edges,unknown};
}

const numbered=/^ {0,3}([1-9]\d{0,2})[.)][ \t]+(.{1,600})$/u;
const toolRole=/^For .{1,165}?, use \x60([A-Za-z][A-Za-z0-9_]{0,70})\x60(?: with ([A-Za-z][A-Za-z0-9_-]{0,35}) from ([A-Za-z][A-Za-z0-9_-]{0,50}) results)?[.]?$/i;
const give=/^(?:return|produce|generate|emit) (?:the |an? )?([A-Za-z][A-Za-z-]{1,35}(?: [A-Za-z][A-Za-z-]{1,35}){1,4})[.]?$/i;
const take=/^(?:use|pass|take) (?:the )?([A-Za-z][A-Za-z-]{1,35}(?: [A-Za-z][A-Za-z-]{1,35}){1,4}) as (?:the )?(?:an? )?(?:input|argument)[.]?$/i;
const entityOut=/^\*\*[^*]{1,80}(?:校验|验证)[^*]{0,30}\*\*[：:].{0,240}返回标准化(?:的)?(?:实体)?信息[（(]/u;
const entityIn=/^\*\*[^*]{1,90}\*\*[：:]将(?:校验|验证)通过的实体信息作为参数[，,]/u;
const unsafe=/\b(?:unless|not|never|optional|example|otherwise|if|when|may|without|or|then|only|first|after|before|as|is|are|to|from|each|their)\b/i;

function usage(rows:PortSection["rows"]){
  const facts:ActionFact[]=[];
  for(const row of rows){
    if(row.kind!=="line")continue;
    const m=numbered.exec(row.text);
    if(!m)continue;
    const solved=toolRole.exec(m[2].trim());
    if(!solved)continue;
    const [,name,field,from]=solved;
    const alias=name.split("_",1)[0];
    facts.push({id:"a"+row.line,name,line:row.line,aliases:[alias],
      ports:field&&from?[{direction:"in",value:field.toLowerCase(),from:from.toLowerCase(),line:row.line}]:[]});
  }
  // "FIELD from ACTION results" declares the role at both sides. It does
  // not imply that the producer runs as part of the consumer's invocation.
  for(const consumer of facts)for(const d of consumer.ports.filter(p=>p.direction==="in")){
    for(const src of facts.filter(x=>x.line<consumer.line&&d.from&&(x.name===d.from||x.aliases.includes(d.from)))){
      if(!src.ports.some(p=>p.direction==="out"&&p.value===d.value))
        src.ports.push({direction:"out",value:d.value,line:d.line});
    }
  }
  return facts;
}

// Nested value declarations are independent facts scoped to adjacent
// numbered parent steps. Unknown sibling content is a barrier.
const fieldRead=/^ {2,3}[-*][ \t]+Read ((?:\x60[A-Za-z][\w-]{0,48}\x60)(?:(?:, | and |, and )\x60[A-Za-z][\w-]{0,48}\x60){0,7}) from (?:the )?[\p{L}\p{N} -]{1,90}[.]?$/iu;
const usingTuple=/^ {2,3}[-*][ \t]+Prepare once per \x60\(([A-Za-z][\w-]{0,48}(?:, *[A-Za-z][\w-]{0,48}){1,7})\)\x60 input[.]?$/i;
function childFacts(rows:PortSection["rows"]):ActionFact[]{
  type Group={n:number;rows:PortSection["rows"]};
  const groups:Group[]=[];
  let current:Group|undefined;
  for(const r of rows){
    const m=r.kind==="line"?numbered.exec(r.text):null;
    if(m){current={n:+m[1],rows:[]};groups.push(current);}
    else if(current&&(r.text.trim()||r.kind!=="line"))current.rows.push(r);
  }
  const out:ActionFact[]=[];
  for(let i=0;i+1<groups.length;i++){
    const a=groups[i],b=groups[i+1];
    if(b.n!==a.n+1||a.rows.length<1||b.rows.length<1)continue;
    const [x,...notes]=a.rows,[y,...after]=b.rows;
    const wait=/^ {2,3}[-*][ \t]+Wait for (?:\x60[A-Za-z][A-Za-z0-9_.-]{0,55}\x60|[A-Za-z0-9 -]{1,70}) before trusting measurements(?: when [^.!?]{1,55})?[.]?$/i;
    const reuse=/^ {2,3}[-*][ \t]+Reuse the prepared handle across [A-Za-z -]{1,55}[.]?$/i;
    if(x.kind!=="line"||y.kind!=="line"||!notes.every(r=>r.kind==="line"&&wait.test(r.text))||
       !after.every(r=>r.kind==="line"&&reuse.test(r.text)))continue;
    const prod=fieldRead.exec(x.text),use=usingTuple.exec(y.text);
    if(!prod||!use)continue;
    const name="field-reader-"+x.line;
    out.push({id:"a"+x.line,name,aliases:[],line:x.line,block:i+1,
      ports:[...prod[1].matchAll(/\x60([A-Za-z][\w-]{0,48})\x60/g)].map(m=>({direction:"out",value:m[1],line:x.line}))});
    out.push({id:"a"+y.line,name:"tuple-input-"+y.line,aliases:[],line:y.line,block:i+1,
      ports:use[1].split(/, */).map(value=>({direction:"in",value,line:y.line,from:name}))});
  }
  return out;
}
export function extractPortFacts(s:PortSection):ActionFact[]{
  if(s.example)return [];
  if(/^usage pattern$/i.test(s.title))return usage(s.rows);
  if(s.role!=="workflow")return [];
  const facts:ActionFact[]=[];
  let block=0,previous=0;
  for(const row of s.rows){
    if(row.kind!=="line"){block++;previous=0;continue;}
    if(!row.text.trim())continue;
    const m=numbered.exec(row.text);
    if(!m){block++;previous=0;continue;}
    if(previous&&+m[1]!==previous+1)block++;
    previous=+m[1];
    const raw=m[2].trim();
    let kind:"in"|"out",value:string,guard:Guard|undefined;
    if(entityOut.test(raw)){kind="out";value="validated-entity";guard="validated";}
    else if(entityIn.test(raw)){kind="in";value="validated-entity";guard="validated";}
    else{
      const supplied=give.exec(raw)?.[1],needed=take.exec(raw)?.[1];
      if(supplied&&!unsafe.test(supplied)){kind="out";value=supplied.toLowerCase();}
      else if(needed&&!unsafe.test(needed)){kind="in";value=needed.toLowerCase();}
      else{block++;continue;}
    }
    const id="a"+row.line;
    facts.push({id,name:id,line:row.line,block,aliases:[],ports:[{direction:kind,value,line:row.line,...(guard?{guard}: {})}]});
  }
  return [...facts,...childFacts(s.rows)];
}
