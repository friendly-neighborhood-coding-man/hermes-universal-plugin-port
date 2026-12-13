import type {PortSection} from "./ports.ts";
export type Condition={kind:"when"|"if"|"only-after"|"after"|"once"|"optional"|"unresolved";text:string;line:number;also?:Condition};
export type DocumentEffect={line:number;section:number;kind:"exec"|"network"|"install"|"write"|"delete"|"permission"|"env"|"secret"|"vcs-publish";program:string;value?:string;condition?:Condition;derivation?:Derivation;scriptEffects?:import("./script-flow.ts").ScriptEffect[]};
import type {Derivation} from "./script-flow.ts";
export type DocumentPort={
  line:number; section:number; direction:"in"|"out"; kind:"cli-option"|"cli-argument"|"workflow-field"|"artifact-template"|"cli-artifact"|"stdout"|"response-field"|"env"|"parameter"|"value-reference";
  value:string; format?:string; guard?:"option-selected"; name?:string; qualifier?:"required"|"optional"|"important"; scope?:"design"; mode?:string;
  form?:"prose-step"|"output-prose"|"api-return"|"lead-in-list"|"fenced-command"|"prose-write"|"prose"|"step-command"; leadIn?:number; condition?:Condition;
  content?:string; evidence?:{line:number;text:string}; derivation?:Derivation;
};
export type DocumentBinding={value:string;lines:[number,number];guard?:"option-selected";conditions?:Condition[];via?:"exec"|"pipe"|"variable"|"value";
  cite?:string;content?:"unresolved";producerCondition?:Condition;persistence?:"unresolved"};
const optionHeading=/^(?:command[- ]line )?(?:options|flags|arguments|parameters)$/i;
const tableHead=/^\|\s*(?:flag|option|argument)\s*\|\s*(?:description|meaning|purpose)\s*\|\s*$/i;
const separator=/^\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|\s*$/;
const outputOption=/^\|\s*\x60(--[a-z][\w-]{0,35})\x60\s*\|\s*(?:outputs?|emits?|returns?|prints?) (?:a |an |the )?(?:structured |machine-readable )?(JSONL|JSON|CSV|TSV|YAML|XML|Markdown|plain text)(?: (?:data|report|results?))?[.]?\s*\|\s*$/i;
const optionUse=/^(?: {0,3}\d{1,3}[.)][ \t]+)?(?:Use|Pass|Pipe|Feed) (?:the )?\x60(--[a-z][\w-]{0,35})\x60 output(?: (?:to feed into|into|to|as input to) (?:other |downstream )?(?:tools?(?: or reports?)?|reports?|programs?))?[.]?$/i;

const designLabel=/^ {4,8}[-*] \*\*(Inputs?|Outputs?)\*\* \(([^()|\x60<>]{2,160})\)[.]?$/i;
const contract=/^(?:context and )?input (?:gathering|requirements|contract|fields)$/i;
const namedField=/^[-*] \*\*([A-Za-z][A-Za-z -]{1,58}):\*\* \S/i;
const outputHeading=/^(?:skill )?(?:outputs?|deliverables|output files)$/i;
const artifact=/^ {0,3}[1-9]\d{0,2}[.)] \*\*\x60(<[a-z][a-z0-9_-]{0,24}>[ A-Za-z0-9_().-]{0,70}\.[A-Za-z0-9]{1,12})\x60\*\* (?:\u2014|-|:) \S/i;

const localCommand=/^ {0,3}[-*] Use \x60(python(?:3)? (?:\{baseDir\}\/)?scripts\/[A-Za-z0-9_-]+\.py(?: [^\x60]+)?)\x60[.]?$/;
const artifactArg=/^<([A-Za-z][A-Za-z0-9_-]{0,39}\.[A-Za-z0-9]{1,12})>$/;
const args=/--[a-z][a-z0-9-]{0,30}|<[A-Za-z0-9_.-]+>|"[A-Za-z0-9_.\/= -]+"|[A-Za-z0-9_.\/=-]+/gy;
const inputFlags=new Set(["--in","--input","--source","--manifest","--check","--build"]);
const outputFlags=new Set(["--out","--output","--deck-out"]);
function commandArtifacts(text:string,line:number,section:number):DocumentPort[]{
 const cmd=localCommand.exec(text)?.[1];
 if(!cmd)return [];
 const argsText=cmd.split(/ (.+)/s)[1].replace(/^[^ ]+ ?/,"");
 const tokens:string[]=[];
 let i=0;
 while(i<argsText.length){
  args.lastIndex=i;
  const token=args.exec(argsText);
  if(!token)return [];
  tokens.push(token[0]);i=args.lastIndex;
  if(i!==argsText.length){if(argsText[i]!==" ")return [];i++;}
 }
 if(tokens.length%2)return [];
 const out:DocumentPort[]=[],seen=new Set<string>();
 for(let j=0;j<tokens.length;j+=2){
  const flag=tokens[j],arg=tokens[j+1];
  if(!/^--[a-z][a-z0-9-]{0,30}$/.test(flag)||arg.startsWith("--")||seen.has(flag))return [];
  seen.add(flag);
  const found=artifactArg.exec(arg);
  if(!found)continue;
  const direction=inputFlags.has(flag)?"in":outputFlags.has(flag)?"out":undefined;
  if(direction)out.push({line,section,direction,kind:"cli-artifact",value:found[1],name:flag});
 }
 return out;
}

const stdout=/^(?:All commands|The (?:skill|tool|command)) (?:outputs?|prints?|emits?) (JSONL|JSON|CSV|TSV|YAML|XML|Markdown) (?:to|on) stdout[.](?: (?:Set |See )[^\r\n]{1,180}[.])?$/i;
const responseUse=/^(?:Returns \x60[A-Za-z0-9.+-]+\/[A-Za-z0-9.+-]+\x60[.] )?Use (?:the )?\x60([A-Za-z][\w-]{0,48})\x60 field from (?:any |the |a )?(?:[\p{L}\p{N}-]+ ){0,5}response (?:directly )?in \x60<[A-Za-z][A-Za-z0-9-]{0,20}>\x60 tags[.]?$/u;
export function extractDocumentPorts(sections:PortSection[]){
 const ports:DocumentPort[]=[];
 for(const s of sections){
  if(s.example)continue;
  let table=0,modeTable=0,design=false,produces=false,conditional=false;
  for(const row of s.rows){
   const legitimateChild=design&&row.raw&&/^ {4,8}[-*] (?:\*\*)?[A-Za-z]/.test(row.raw);
   const inlineData=row.raw&&/^(?: {0,3}[-*] Use \x60python| {0,3}[1-9]\d{0,2}[.)] \*\*\x60<|(?:Returns \x60|Use ))/.test(row.raw)&&
     !/<\/?[A-Za-z][^>]{0,100}>/.test(row.raw.replace(/\x60[^\x60\n]+\x60/g,""));
   const r=legitimateChild||inlineData?{...row,text:row.raw!,kind:"line"}:row;
   if(r.kind!=="line"||r.text.length>500){table=0;modeTable=0;design=false;produces=false;conditional=false;continue;}
   const t=r.text.trim();
   if(!t){table=0;modeTable=0;design=false;continue;}
   if(/^ {0,3}\S/.test(r.text)){
    const consoleOutput=/^(?:script commands|commands|usage|output(?: format)?)$/i.test(s.title)?stdout.exec(t):null;
    if(consoleOutput)ports.push({line:r.line,section:s.line,direction:"out",kind:"stdout",value:"stdout",format:consoleOutput[1].toLowerCase()});
    const consume=responseUse.exec(t);
    if(consume)ports.push({line:r.line,section:s.line,direction:"in",kind:"response-field",value:consume[1]});
   }
   if(s.role==="workflow"||/^quick start$/i.test(s.title)){
    const n=/^ {0,3}[1-9][0-9]{0,2}[.)] (.+)$/.exec(r.text);
    if(n)conditional=/\b(?:if|unless|when|never|optional|otherwise|do not|may)\b/i.test(n[1]);
    else if(/^ {0,3}[-*] (?:If|Unless|When|Never|Do not|Otherwise)\b/i.test(r.text))conditional=true;
    if(!conditional)ports.push(...commandArtifacts(r.text,r.line,s.line));
   }
   if(s.role==="workflow"){
    if(/^ {0,3}[1-9]\d{0,2}[.)]\s/.test(r.text))design=false;
    if(/^ {1,3}[-*] (?:For each [A-Za-z -]{1,50}, )?(?:design|describe|specify) (?:a |the )?(?:\*\*)?(?:pipeline|component|workflow)(?:\*\*)?(?: describing)?[:]$/i.test(r.text))design=true;
    else if(design){
     const label=designLabel.exec(r.text);
     if(label)ports.push({line:r.line,section:s.line,direction:/^in/i.test(label[1])?"in":"out",kind:"workflow-field",value:label[2],scope:"design"});
     if(!/^ {4,8}[-*] /.test(r.text))design=false;
    }
   }
   const qualifier=s.title.toLowerCase();
   if(s.parent&&contract.test(s.parent)&&(qualifier==="required"||qualifier==="optional"||qualifier==="important")){
    const field=namedField.exec(r.text);
    if(field)ports.push({line:r.line,section:s.line,direction:"in",kind:"workflow-field",value:field[1].toLowerCase(),qualifier});
   }
   if(outputHeading.test(s.title)){
    if(/^The (?:skill|tool|command) (?:produces|returns|outputs):$/i.test(t))produces=true;
    else if(produces){
     const item=artifact.exec(r.text);
     if(item)ports.push({line:r.line,section:s.line,direction:"out",kind:"artifact-template",value:item[1]});
     else produces=false;
    }
   }

   if(/^(?:(?:two|three|supported|operating|execution|usage) )?modes?$/i.test(s.title)){
    if(/^\|\s*Mode\s*\|\s*When to Use\s*\|\s*Inputs?\s*\|\s*Outputs?\s*\|$/i.test(t)){modeTable=1;continue;}
    if(modeTable===1&&/^\|(?:\s*:?-{3,}:?\s*\|){4}$/.test(t)){modeTable=2;continue;}
    if(modeTable===2){
     const cells=t.startsWith("|")&&t.endsWith("|")?t.slice(1,-1).split("|").map(x=>x.trim()):[];
     if(cells.length===4&&cells.every(x=>x.length>0&&x.length<=160)){
      const mode=cells[0].replace(/^\*\*(.+)\*\*$/,"$1");
      if(/^[\p{L}\p{N}][\p{L}\p{N} \u2014–/-]{0,45}$/u.test(mode))
       for(const [direction,value] of [["in",cells[2]],["out",cells[3]]] as const)
        if(!/^(?:n\/a|none|-|\u2014)$/i.test(value))
         ports.push({line:r.line,section:s.line,direction,kind:"workflow-field",value,mode});
      continue;
     }
    }
    modeTable=0;
   }
   if(optionHeading.test(s.title)){
    if(tableHead.test(t)){table=1;continue;}
    if(table===1&&separator.test(t)){table=2;continue;}
    if(table===2&&t.startsWith("|")){
     const o=outputOption.exec(t);
     if(o)ports.push({line:r.line,section:s.line,direction:"out",kind:"cli-option",value:o[1],format:o[2].toLowerCase(),guard:"option-selected"});
     continue;
    }
    table=0;
   }
   const u=s.role==="workflow"?optionUse.exec(r.text):null;
   if(u)ports.push({line:r.line,section:s.line,direction:"in",kind:"cli-option",value:u[1],guard:"option-selected"});
  }
 }
 const key=(p:DocumentPort)=>p.kind==="cli-artifact"?"artifact:"+p.section+":"+p.value:"option:"+p.value;
 const owners=new Map<string,DocumentPort[]>();
 for(const p of ports)if(p.direction==="out"&&(p.kind==="cli-option"||p.kind==="cli-artifact")){const id=key(p);let list=owners.get(id);if(!list)owners.set(id,list=[]);list.push(p);}
 const bindings:DocumentBinding[]=[];
 for(const p of ports){
  if(p.direction!=="in"||(p.kind!=="cli-option"&&p.kind!=="cli-artifact"))continue;
  const matching=owners.get(key(p));
  if(matching?.length===1&&matching[0].line<p.line)
   bindings.push({value:p.value,lines:[matching[0].line,p.line],...(p.guard?{guard:p.guard}:{})});
 }
 return {ports,bindings};
}
