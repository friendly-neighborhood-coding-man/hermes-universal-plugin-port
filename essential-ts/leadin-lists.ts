// A list whose items take their input/output role from an explicit lead-in
// line or heading. Items are declarations with the lead-in line as provenance;
// no reads, writes, edges or order are inferred. Lead-ins that are negated,
// reference/example framing, or alternative ("unless") are not roles.
import type {PortSection} from "./ports.ts";
import type {DocumentPort,Condition} from "./document-ports.ts";
type Role={direction:"in"|"out";verbs:boolean;condition?:Condition;line:number};
const item=/^( {0,3})(?:[-*+]|\d{1,3}[.)])[ \t]+(.{1,400})$/;
const negated=/\b(?:not|never|don'?t|avoid|unless|except)\b/i;
const framing=/\b(?:examples?|e\.g|phrasing|features?|references?|such as|like|format|rules?|style|notes?|guidelines?|tips?|options?)\b/i;
const subject="(?:this|it|the (?:setup )?(?:script|scripts|command|tool|skill))";
const outAll=new RegExp(`^${subject}(?: also)? (?:creates?|writes?|generates?|produces?|outputs?|returns?)(?: the following)?$`,"i");
const outVerbs=new RegExp(`^(?:${subject} will|sets up [^:]{1,80})$`,"i");
const outGeneric=/^(?:outputs?|deliver(?:ables?)?)(?: [^:]{0,80})?$/i;
const inLead=/^(?:(?:collect|gather|ask(?: for)?|capture|request)(?: [^:]{0,60})?|inputs?(?: needed| required)?|required inputs|useful inputs include|[^:]{0,60}\bthe user provides)$/i;
const inHeading=/^(?:inputs?(?: needed| required)?|required inputs)$/i;
const outHeading=/^(?:what (?:it|this skill|the skill|the script) (?:returns|produces|creates|outputs)|outputs?|deliverables)$/i;
const actionVerb=/^(?:creates?|adds?|writes?|generates?|patch(?:es)?|updates?|produces?|saves?)\b/i;
function lead(text:string,line:number):Role|undefined{
 const raw=text.trim().replace(/\*\*/g,"");
 if(!raw.endsWith(":"))return;
 const clause=raw.slice(0,-1).split(/(?<=[.!?])\s+/).pop()!.trim();
 if(framing.test(clause))return;
 const c=/\b(if|when)\b (.{2,80})$/i.exec(clause);
 if(negated.test(c?clause.slice(0,c.index):clause)||(c&&/\b(?:unless|except|or)\b/i.test(c[2])))return;
 const condition:Condition|undefined=c?{kind:c[1].toLowerCase() as "if"|"when",text:c[0],line}:undefined;
 const bare=c?clause.slice(0,c.index).trim():clause;
 let role:Role|undefined;
 if(outAll.test(bare))role={direction:"out",verbs:false,line};
 else if(outVerbs.test(bare))role={direction:"out",verbs:true,line};
 else if(outGeneric.test(bare))role={direction:"out",verbs:false,line};
 else if(inLead.test(bare)||(c&&inLead.test(clause)))role={direction:"in",verbs:false,line};
 return role&&condition?{...role,condition}:role;
}
function value(body:string,verbs:boolean){
 if(verbs){
  const code=/^\x60([^\x60]{1,120})\x60/.exec(body)??(actionVerb.test(body)?/\x60([^\x60]{1,120})\x60/.exec(body):null);
  if(code)return code[1];
  return actionVerb.test(body)?body.replace(actionVerb,"").trim().split(/\s+(?:\(|—|–|- |to |with )/)[0]:undefined;
 }
 const bold=/^\*\*([^*]{1,80}?)[:：]?\*\*/.exec(body);if(bold)return bold[1].trim();
 const code=/^\x60([^\x60]{1,120})\x60/.exec(body);if(code)return code[1];
 const plain=body.split(/\s+(?:\(|—|–|- )|[:：]/)[0].trim();
 return plain.length>=2&&plain.length<=80?plain:undefined;
}
export function extractLeadInLists(sections:PortSection[]):DocumentPort[]{
 const ports:DocumentPort[]=[];
 for(const s of sections){
  if(s.example)continue;
  const title=s.title.replace(/:\s*$/,"").trim();
  let pending:Role|undefined=inHeading.test(title)?{direction:"in",verbs:false,line:s.line}:outHeading.test(title)?{direction:"out",verbs:false,line:s.line}:undefined;
  let active:Role|undefined,indent=-1;
  for(const r of s.rows){
   // A placeholder such as <feature> inside a code span is data, not embedded markup.
   const inline=r.kind==="skip"&&r.raw!==undefined&&item.test(r.raw)&&!/<\/?[A-Za-z][^>]{0,100}>/.test(r.raw.replace(/\x60[^\x60\n]+\x60/g,""));
   if(r.kind!=="line"&&!inline){pending=undefined;active=undefined;continue;}
   const t=inline?r.raw!:r.text;
   if(!t.trim())continue;
   const m=item.exec(t);
   if(m&&(active||pending)){
    if(!active){active=pending;pending=undefined;indent=m[1].length;}
    if(m[1].length!==indent)continue;
    let body=m[2].trim(),condition=active!.condition;
    const opt=/^\((?:optional|可选)\)\s*|^optional (?=\x60)/i.exec(body);
    if(opt){body=body.slice(opt[0].length);condition={kind:"optional",text:"optional",line:r.line};}
    if(negated.test(body.split(/[.(—]/)[0]))continue;
    const v=value(body,active!.verbs);
    if(v)ports.push({line:r.line,section:s.line,direction:active!.direction,kind:"workflow-field",value:v,form:"lead-in-list",leadIn:active!.line,...(condition?{condition}:{})});
    continue;
   }
   active=undefined;pending=m?undefined:lead(t,r.line);
  }
 }
 return ports;
}
