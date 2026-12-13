import {extractDocumentPorts,type DocumentPort,type DocumentBinding,type DocumentEffect} from "./document-ports.ts";
import {holdTier} from "./hold-tiers.ts";
import {extractHiddenSurfaces,type HiddenSurface} from "./hidden-surface.ts";
import {scanPackage,type PackageFile} from "./package-scan.ts";
import {extractDirectives,type DirectiveEffect} from "./directive-layer.ts";
import {bindPorts,extractPortFacts} from "./ports.ts";
import {extractProsePorts} from "./value-conditions.ts";
import {extractInputTables} from "./io-tables.ts";
import {extractLeadInLists} from "./leadin-lists.ts";
import {extractShell} from "./shell-layer.ts";
import {createHash} from "node:crypto";
import {openSync,closeSync,fstatSync,readSync} from "node:fs";
import {resolve} from "node:path";
import {fileURLToPath} from "node:url";

export type Op = "input"|"configure"|"branch"|"identity"|"opaque-transform"|"select"|"segment"|
  "extract"|"normalize"|"emit"|"review"|"opaque-step"|"read-file"|"copy-file"|"write-file"|"cli-produce"|"cli-consume"|"declared-action";
type Port = "document"|"text"|"scope"|"segments"|"records"|"report"|"file-bytes"|"value"|"artifact";
type Guard = {branch:string;outcome:"text"|"other"|"present"|"absent"};
type Alternative = {outcome:Guard["outcome"];valueFrom:string};
type Step = {id:string;op:Op;lines:number[];uses:string[];after?:string[];produces?:Port;guard?:Guard;
  name?:string;bindings?:{value:string;lines:number[];guard?:"validated"}[];alternatives?:Alternative[];format?:string;resource?:string;implementation?:"UNKNOWN"};
type Workflow = {line:number;steps:Step[]};
export type SkillFlow = {schema:"uvp.static-skill-flow/1";status:"MODELED_SUBSET"|"PARTIAL";
  sourceHash:string;authorizesExecution:false;authorizesInstall:false;
  documentPorts:DocumentPort[];documentBindings:DocumentBinding[];documentEffects:DocumentEffect[];
  workflows:Workflow[];unresolved:{line:number;reason:string}[];
  hiddenSurfaces?:HiddenSurface[];packageFiles?:PackageFile[];
  directiveEffects?:DirectiveEffect[];directiveScan?:{candidates:number;dataFiles:number}};
const MAX=128*1024;
type Row={line:number;text:string;raw?:string;kind:"line"|"skip"|"fence-command"|"fence-unresolved"};
type Fence={line:number;lang:string;intro:string;introLine?:number;body:{line:number;text:string}[]};
type Section={title:string;parent?:string;line:number;level:number;role:"workflow"|"input"|"file-writes"|"commands"|"other";example:boolean;rows:Row[];fences?:Fence[]};
const isWorkflow=/^(?:(?:[\p{L}\p{N}][\p{L}\p{N} -]{0,50}) )?(?:workflows?|procedures?|steps|pipeline)$/iu;
const isInput=/^(?:input(?: scope| formats?| requirements?| contract)?|accepted inputs?)$/i;
const isExample=/\b(?:examples?|samples?|demos?|tutorials?|illustrations?)\b/i;
const heading=/^ {0,3}(#{1,6})[ \t]+([^\n]+?)\s*#*\s*$/;
const fence=/^( {0,3})(\x60{3,}|~{3,})([^\n]*)$/;
const step=/^ {0,3}([1-9]\d{0,2})[.)][ \t]+(.{1,500})$/;
const actionStart=/^(?:read|write|get|fetch|collect|locate|confirm|select|record|review|create|initialize|generate|process|migrate|register|clean up|check|validate|calculate|compare|update|display|send|retrieve|load|save|choose|build|add|pass|verify|identify|estimate|convert|route|simulate|make|output|return)\b[ \t]+\S/i;
const childBullet=/^ {2,}[+*-][ \t]+(.{1,100})$/;
const neutralChild=/^(?:what is (?:confirmed |likely )?(?:low|known|available|unclear)|[\p{L}\p{N} -]{1,65} (?:report|items?|groups?|ingredients|mode|format|input|output|rescue|restock|top-up|stock-up|reset))$/iu;
const disqualify=/\b(?:if|when|unless|never|don.t|not|only|optional|may|otherwise|except|example)\b/i;
const inputText=/^[-+*][ \t]+(?:\*\*)?(?:plain text(?: strings?| input)?|markdown(?: text)?|text copied from [\w ,/-]{1,140})(?:\*\*)?\.?$/i;
const convertText=/^(?:If (?:the )?(?:user (?:provides|supplies|uploads) )?(?:a |the )?(?:file in (?:another|a different|a non-text) format|input is not (?:already )?text|file is not (?:plain )?text))[,:]\s*(?:first )?convert (?:it|the file|the input) (?:to|into) (?:plain )?text(?: first)?(?:,\s*then (?:use this skill|continue|process the text)| before (?:processing|continuing|running the workflow))?\.?$/i;

function parseSections(lines:string[],hold:(n:number,r:string)=>void){
  const sections:Section[]=[];
  const levels:{level:number;example:boolean;workflow:boolean;title:string}[]=[];
  let active:Section|undefined, fenced:{marker:string;line:number;shell:boolean;body:Row[];lang:string;intro:string;introLine:number;all:{line:number;text:string}[]}|undefined, comment=false, lastText="", lastLine=0;
  let front=/^---[ \t]*$/.test(lines[0]??"");
  for(const [i,text] of lines.entries()){
    const line=i+1;
    if(front){
      if(line>1&&/^(?:---|\.\.\.)[ \t]*$/.test(text))front=false;
      continue;
    }
    const fm=fence.exec(text);
    if(fenced){
      if(fm&&fm[2][0]===fenced.marker[0]&&fm[2].length>=fenced.marker.length&&!fm[3].trim()){
        const commands=fenced.body.filter(x=>x.text&&!x.text.startsWith("#"));
        if(fenced.shell&&commands.length===1)active?.rows.push(commands[0]);
        else active?.rows.push({line:fenced.line,text:"",kind:"fence-unresolved"});
        if(active)(active.fences??=[]).push({line:fenced.line,lang:fenced.lang,intro:fenced.intro,introLine:fenced.introLine,body:fenced.all});
        fenced=undefined;
      }else{
       if(fenced.all.length<20000)fenced.all.push({line,text}); // rules/8: was 200 lines, which cut long package scripts silently
       if(fenced.shell&&fenced.body.length<4){
        const normalized=text.trim();
        if(normalized&&!normalized.startsWith("#"))fenced.body.push({line,text:normalized,kind:"fence-command"});
       }
      }
      continue;
    }
    if(comment||text.includes("<!--")){
      comment=text.lastIndexOf("<!--")>text.lastIndexOf("-->")||(comment&&!text.includes("-->"));
      active?.rows.push({line,text:"",kind:"skip"});
      continue;
    }
    if(fm){if(active?.role==="workflow")hold(line,"fenced-implementation-not-modeled");fenced={marker:fm[2],line,shell:/^(?:bash|sh|shell)?$/.test(fm[3].trim().toLowerCase()),body:[],lang:fm[3].trim().toLowerCase(),intro:lastText,introLine:lastLine,all:[]};active?.rows.push({line,text:"",kind:"skip"});continue;}
    if(/^(?: {0,3}>| {4}|\t)/.test(text)||/<\/?[A-Za-z][^>]{0,100}>/.test(text)){
      if(active?.role==="workflow")hold(line,"quoted-or-embedded-step-not-modeled");
      active?.rows.push({line,text:"",raw:text,kind:"skip"});
      continue;
    }
    if(text.trim()){lastText=text;lastLine=line;}
    const hd=heading.exec(text);
    if(hd){lastText="";
      const n=hd[1].length;
      while(levels.length&&levels.at(-1)!.level>=n)levels.pop();
      const example=isExample.test(hd[2])||levels.some(h=>h.example);
      const isInputHeading=isInput.test(hd[2]);
      const workflow=!isInputHeading&&(isWorkflow.test(hd[2])||/^(?:(?:完整|核心|标准))?工作流程$/.test(hd[2])||levels.some(x=>x.workflow));
      const parent=levels.at(-1)?.title;
      levels.push({level:n,example,workflow,title:hd[2]});
      active={title:hd[2],parent,line,level:n,role:/^file writes$/i.test(hd[2])?"file-writes":/^commands$/i.test(hd[2])?"commands":workflow?"workflow":isInputHeading?"input":"other",example,rows:[]};
      sections.push(active);
    }else active?.rows.push({line,text,kind:"line"});
  }
  if(front)hold(1,"unclosed-frontmatter");
  if(fenced)hold(fenced.line,"unclosed-fence");
  if(comment)hold(lines.length||1,"unclosed-comment");
  return sections;
}
function operation(raw:string):{op:Op;expects:Port[];produces?:Port;format?:string}|undefined{
  const s=raw.trim().replace(/^\*\*[^*:]{1,60}\*\*:[ \t]+/,"").replace(/^\*\*([^*]{1,120})\*\*/, "$1").replace(/\s+/g," ");
  if(disqualify.test(s))return;
  if(/^(?:define|choose|set) (?:the )?extraction scope(?: and output granularity)?[.!]?$/i.test(s))
    return {op:"configure",expects:[],produces:"scope"};
  if(/^(?:segment|split|divide) (?:the )?(?:(?:input|source|raw) )?(?:text|document text|content) into (?:sentences?(?: and paragraphs?)?|paragraphs?|chunks?|tokens?|lines?)[.!]?$/i.test(s))
    return {op:"segment",expects:["text"],produces:"segments"};
  if(/^extract (?:the )?(?:entities|relations|attributes|events|facts|named entities)(?:(?:,? and |, )(?:entities|relations|attributes|events|facts|named entities))*(?: with (?:their )?evidence)?[.!]?$/i.test(s))
    return {op:"extract",expects:["segments","records","text"],produces:"records"};
  if(/^normalize (?:the )?(?:extracted records|records|results|aliases|predicates|duplicate(?:d)? records)(?:(?:,? and |, )(?:aliases|predicates|duplicate(?:d)? records))*[.!]?$/i.test(s))
    return {op:"normalize",expects:["records"],produces:"records"};
  const fmt=/^(?:export|return|output) (?:the )?(?:triples|records|results|facts)(?:(?: in| as) (JSONL|JSON|TSV|CSV|Markdown)|\.\s+Default output is (JSONL|JSON|TSV|CSV|Markdown))?[.!]?$/i.exec(s);
  if(fmt)return {op:"emit",expects:["records"],produces:"report",...(fmt[1]||fmt[2]?{format:(fmt[1]??fmt[2]).toLowerCase()}: {})};
  if(/^review ambiguities before (?:finalizing|treating (?:the )?output as final)[.!]?$/i.test(s))
    return {op:"review",expects:["report"]};
  if(actionStart.test(s))
    return {op:"opaque-step",expects:[]};
}

const pathToken=/^(?:~\/)?[A-Za-z0-9._-]+(?:\/[A-Za-z0-9._-]+){0,15}$/;
function resource(s:string){
  return s.length<=150&&pathToken.test(s)&&!s.split("/").some(p=>p==="."||p==="..")?s:undefined;
}
function fileWriteWorkflows(sections:Section[],hold:(n:number,r:string)=>void):Workflow[]{
  const result:Workflow[]=[];
  for(const section of sections.filter(s=>s.role==="file-writes"&&!s.example)){
    const w:Workflow={line:section.line,steps:[]};
    for(const row of section.rows){
      if(row.kind!=="line"||!row.text.trim())continue;
      if(w.steps.length+4>120){hold(row.line,"step-limit");break;}
      const raw=row.text.trim().replace(/\*\*/g,"");
      const m=/^The [A-Za-z0-9 -]{1,100} commands? (?:saves?|writes?) (?:the )?[A-Za-z0-9 -]{1,60} to \x60([^\x60]+)\x60(?: \([^()\r\n]{1,180}\))?(?:[.]|$)/i.exec(raw);
      if(!m){hold(row.line,"unresolved-file-write-reference");continue;}
      const dst=resource(m[1]);if(!dst){hold(row.line,"unresolved-file-resource");continue;}
      const tail=raw.slice(m[0].length).trim();
      const before=/^Existing file is backed up to \x60([^\x60]+)\x60 before modification[.]?$/i.exec(tail);
      const backup=before?resource(before[1]):undefined;
      const activeInput=dst&&/^(?:The )/i.test(raw);
      if(!activeInput||(tail&&!backup)||backup===dst){hold(row.line,"unresolved-file-write-sequence");continue;}
      const add=(s:Omit<Step,"id"|"lines">)=>{const node={...s,id:"s"+(w.steps.length+1),lines:[row.line]};w.steps.push(node);return node;};
      const incoming=add({op:"input",uses:[],produces:"value"});
      let copy:Step|undefined;
      if(backup){
        const old=add({op:"read-file",uses:[],produces:"file-bytes",resource:dst});
        copy=add({op:"copy-file",uses:[old.id],resource:backup});
      }
      add({op:"write-file",uses:[incoming.id],resource:dst,after:copy?[copy.id]:[]});
    }
    if(w.steps.length)result.push(w);
  }
  return result;
}


type Command={line:number;body:string};
type Listed={no:number;commands:Command[];ambiguous:boolean};
const inlineExec=/^(?:\*\*[^*]{1,100}\*\*:?\s*)?\x60(exec [^\x60]{1,300})\x60\.?$/i;
const safeArgPath=/^[A-Za-z0-9_-]+(?:[.-][A-Za-z0-9_-]+)*(?:\/[A-Za-z0-9_-]+(?:[.-][A-Za-z0-9_-]+)*){0,8}\.[A-Za-z0-9]{1,10}$/;
function commandArgs(s:string):string[]|undefined{
  if(!/^[A-Za-z0-9._/ \t=-]{1,350}$/.test(s))return;
  return s.trim().replace(/^exec[ \t]+/,"").split(/[ \t]+/);
}
function producer(c:Command){
  const argv=commandArgs(c.body);
  if(!argv||argv.length!==5||!/^[\w-]+$/.test(argv[0]))return;
  const args=new Map([[argv[1],argv[2]],[argv[3],argv[4]]]);
  const from=argv[1]==="--output"?argv[3]:argv[1];
  const input=args.get(from),output=args.get("--output");
  if(!["--input","--image_path","--image-path"].includes(from)||!input||!output||
     !safeArgPath.test(input)||!safeArgPath.test(output)||input===output)return;
  return {line:c.line,input,output};
}
function consumes(c:Command,artifact:string){
  const argv=commandArgs(c.body);
  return Boolean(argv&&argv.length===3&&/^python(?:3)?$/.test(argv[0])&&
    /^scripts\/[\w-]+\.py$/.test(argv[1])&&argv[2]===artifact);
}
function commandWorkflows(sections:Section[],hold:(n:number,r:string)=>void):Workflow[]{
 const result:Workflow[]=[];
 for(const s of sections.filter(s=>s.role==="workflow"&&!s.example)){
  const blocks:Listed[]=[];let b:Listed|undefined;
  for(const row of s.rows){
   if(row.kind==="fence-command"){b?.commands.push({line:row.line,body:row.text});continue;}
   if(row.kind==="fence-unresolved"){if(b)b.ambiguous=true;continue;}
   if(row.kind!=="line"||!row.text.trim())continue;
   const m=step.exec(row.text);
   if(m){
    b={no:+m[1],commands:[],ambiguous:disqualify.test(m[2])};
    blocks.push(b);
    const inline=inlineExec.exec(m[2].trim());
    if(inline)b.commands.push({line:row.line,body:inline[1]});
   }else if(b){
    const inline=inlineExec.exec(row.text.trim());
    if(inline)b.commands.push({line:row.line,body:inline[1]});
    else b.ambiguous=true;
   }
  }
  for(let i=1;i<blocks.length;i++){
   const a=blocks[i-1],b=blocks[i];
   if(a.ambiguous||b.ambiguous||b.no!==a.no+1||a.commands.length!==1||b.commands.length!==1)continue;
   const p=producer(a.commands[0]),c=b.commands[0];
   if(!p||!consumes(c,p.output))continue;
   result.push({line:s.line,steps:[
    {id:"s1",op:"input",lines:[p.line],uses:[],resource:p.input,produces:"artifact"},
    {id:"s2",op:"cli-produce",lines:[p.line],uses:["s1"],resource:p.output,produces:"artifact"},
    {id:"s3",op:"cli-consume",lines:[c.line],uses:["s2"],resource:p.output,implementation:"UNKNOWN"}
   ]});
   hold(c.line,"command-argument-handoff-only-implementation-unverified");
  }
 }
 return result;
}

const noArgs=/^[-*] \*\*Without arguments\*\*:[ \t]+displays? the most recent (?:\d{1,3} )?entries from (?:that|the) category[.]?$/i;
const argsLog=/^[-*] \*\*With arguments\*\*:[ \t]+logs? (?:the )?input with a timestamp and saves? (?:it )?to (?:the )?category log file[.]?$/i;
function argumentModes(sections:Section[],hold:(n:number,r:string)=>void):Workflow[]{
  const out:Workflow[]=[];
  for(const s of sections.filter(x=>x.role==="commands"&&!x.example)){
    for(let i=1;i<s.rows.length;i++){
      const no=s.rows[i-1],yes=s.rows[i];
      if(no.kind!=="line"||yes.kind!=="line"||yes.line!==no.line+1||
         !noArgs.test(no.text.trim())||!argsLog.test(yes.text.trim()))continue;
      out.push({line:s.line,steps:[
        {id:"s1",op:"input",uses:[],lines:[yes.line],produces:"value"},
        {id:"s2",op:"branch",uses:["s1"],lines:[no.line,yes.line]},
        {id:"s3",op:"opaque-transform",uses:[],lines:[no.line],produces:"records",implementation:"UNKNOWN",
          guard:{branch:"s2",outcome:"absent"}},
        {id:"s4",op:"emit",uses:["s3"],lines:[no.line],guard:{branch:"s2",outcome:"absent"}},
        {id:"s5",op:"write-file",uses:["s1"],lines:[yes.line],resource:"category-log",guard:{branch:"s2",outcome:"present"}}
      ]});
      hold(no.line,"argument-mode-read-source-not-declared");
      hold(yes.line,"category-log-path-not-declared");
    }
  }
  return out;
}
// files: the package's other text files by package-relative path, read as data only (never executed).
// The converter: the core document reader, then the hidden-surface pass and the package inventory.
// Hard-tier holds are never dropped by the 256-entry cap.
export function convertSkill(source:string,files?:Record<string,string>,opts:{unreadableFiles?:{path:string;reason:string}[]}={}):SkillFlow{
  const report=convertCore(source,files);
  // A document-boundary hold does not stop the analysis: package files, hidden surfaces and directives are still read,
  // so a threat found there always outranks the hold (verdict-rules/4).
  const hold=(line:number,reason:string)=>{
    report.status="PARTIAL";
    if((report.unresolved.length<256||holdTier(reason)==="hard")&&!report.unresolved.some(x=>x.line===line&&x.reason===reason))report.unresolved.push({line,reason});
  };
  const normalized=source.replace(/^\uFEFF/,"").replace(/\r\n/g,"\n");
  const hidden=extractHiddenSurfaces(normalized);
  for(const h of hidden.holds)hold(h.line,h.reason);
  if(hidden.surfaces.length)report.hiddenSurfaces=hidden.surfaces;
  // Directive layer: action-demanding prose and data literals as effects (directive-layer.ts).
  const directives=extractDirectives(normalized,files??{});
  if(directives.effects.length)report.directiveEffects=directives.effects;
  if(directives.candidates||directives.dataFiles)report.directiveScan={candidates:directives.candidates,dataFiles:directives.dataFiles};
  if(files||opts.unreadableFiles?.length){
    const lines=normalized.split("\n");
    const commandLines=new Set<number>([...report.documentEffects.map(e=>e.line),...report.documentPorts.filter(p=>!/^prose/.test(p.form??"")).map(p=>p.line)]);
    const commandText=[...commandLines].map(l=>lines[l-1]??"").join("\n");
    report.packageFiles=scanPackage(normalized,commandText,files??{},(doc:string)=>convertCore(doc),opts.unreadableFiles);
    for(const f of report.packageFiles)if(f.holds.length)report.status="PARTIAL";
  }
  return report;
}
function convertCore(source:string,files?:Record<string,string>):SkillFlow{
  const normalized=source.replace(/^\uFEFF/,"").replace(/\r\n/g,"\n");
  const report:SkillFlow={schema:"uvp.static-skill-flow/1",status:"MODELED_SUBSET",
    sourceHash:createHash("sha256").update(normalized,"utf8").digest("hex"),
    authorizesExecution:false,authorizesInstall:false,documentPorts:[],documentBindings:[],documentEffects:[],workflows:[],unresolved:[]};
  const hold=(line:number,reason:string)=>{
    report.status="PARTIAL";
    if((report.unresolved.length<256||holdTier(reason)==="hard")&&!report.unresolved.some(x=>x.line===line&&x.reason===reason))report.unresolved.push({line,reason});
  };
  if(Buffer.byteLength(source,"utf8")>MAX||/[\x00-\x08\x0b-\x1f\x7f\u0085\u2028\u2029]/.test(normalized)){
    hold(1,"document-boundary-not-supported");return report;
  }
  const sections=parseSections(normalized.split("\n"),hold);
  const declared=extractDocumentPorts(sections);
  const prose=extractProsePorts(sections);
  // rules/7: the skill's own declared name (front matter), for its own install path.
  const fm=/^---\n([\s\S]*?)\n---(?:\n|$)/.exec(normalized);
  const selfName=fm?/^name\s*:\s*["']?([\w.-]+)["']?\s*$/m.exec(fm[1])?.[1]:undefined;
  const fencedFiles=extractShell(sections,files,selfName);
  report.documentEffects=fencedFiles.effects.sort((a,b)=>a.line-b.line);
  for(const h of fencedFiles.holds)hold(h.line,h.reason);
  const known=[...declared.ports,...prose.ports,...extractInputTables(sections),...fencedFiles.ports.filter(p=>!declared.ports.some(k=>k.line===p.line&&k.direction===p.direction&&k.value===p.value))];
  const listed=extractLeadInLists(sections).filter(p=>!known.some(k=>k.line===p.line&&k.direction===p.direction));
  report.documentPorts=[...known,...listed].sort((a,b)=>a.line-b.line);
  report.documentBindings=[...declared.bindings,...prose.bindings,...fencedFiles.bindings.filter(b=>!declared.bindings.some(d=>d.lines[0]===b.lines[0]&&d.lines[1]===b.lines[1]))];
  for(const u of prose.unresolved)hold(u.line,u.reason);
  for(const fact of report.documentPorts)hold(fact.line,"declared-port-only-implementation-unverified");
  const workflows=sections.filter(s=>s.role==="workflow"&&!s.example);
  const inputs=sections.filter(s=>s.role==="input"&&!s.example);
  report.workflows.push(...fileWriteWorkflows(sections,hold),...commandWorkflows(sections,hold),...argumentModes(sections,hold));
  for(const section of sections){
    const facts=extractPortFacts(section);
    if(!facts.length)continue;
    const {edges,unknown}=bindPorts(facts);
    for(const u of unknown)hold(u.line,u.reason);
    if(!edges.length)continue;
    const linked=new Set(edges.flatMap(e=>[e.from,e.to]));
    report.workflows.push({line:section.line,steps:facts.filter(f=>linked.has(f.id)).map(f=>{
      const incoming=edges.filter(e=>e.to===f.id);
      return {id:f.id,op:"declared-action",name:f.name,lines:[f.line],uses:[...new Set(incoming.map(e=>e.from))],
        bindings:incoming.map(e=>({value:e.value,lines:e.lines,...(e.guard?{guard:e.guard}: {})})),implementation:"UNKNOWN"};
    })});
    hold(section.line,"declared-value-bindings-only-implementation-unverified");
  }
  if(!workflows.length){if(!report.workflows.length)hold(1,"no-supported-workflow-section");return report;}
  const textLines=inputs.flatMap(s=>s.rows.filter(x=>x.kind==="line"&&inputText.test(x.text.trim())).map(x=>x.line));
  const conversions=inputs.flatMap(s=>s.rows.filter(x=>x.kind==="line"&&convertText.test(x.text.trim())));
  for(const sect of workflows){
    let last:Step|undefined, earlier:Step|undefined, segments:Step|undefined,number=0, broken=false;
    const w:Workflow={line:sect.line,steps:[]};
    const add=(s:Omit<Step,"id">)=>{const n={...s,id:"s"+(w.steps.length+1)};w.steps.push(n);return n;};
    const scopesShared=workflows.length===1&&inputs.length===1;
    if(!scopesShared&&(textLines.length||conversions.length))hold(sect.line,"input-contract-ownership-unclear");
    for(const row of sect.rows){
      if(w.steps.length>=120){hold(row.line,"step-limit");break;}
      if(row.kind!=="line"){broken=broken||number>0;last=undefined;earlier=undefined;continue;}
      if(!row.text.trim())continue;
      const child=childBullet.exec(row.text);
      if(number>0&&child&&neutralChild.test(child[1].trim())&&!actionStart.test(child[1].trim())&&!disqualify.test(child[1]))continue;
      const m=step.exec(row.text);
      if(!m){if(number>0){last=undefined;earlier=undefined;broken=true;hold(row.line,"unmodeled-workflow-prose");}continue;}
      if(+m[1]!==number+1){last=undefined;earlier=undefined;broken=true;hold(row.line,"non-contiguous-numbered-steps");}
      number=+m[1];
      const item=operation(m[2]);
      if(!item){last=undefined;earlier=undefined;broken=true;hold(row.line,"unmodeled-workflow-step");continue;}
      if(!last&&!broken&&item.op==="segment"&&(number===1
           || (number===2&&w.steps.length===1&&w.steps[0].op==="configure"))){
        if(scopesShared&&conversions.length===1&&textLines.length){
          const line=conversions[0].line, source=add({op:"input",lines:[...textLines,line].sort((a,b)=>a-b),uses:[],produces:"document"});
          const branch=add({op:"branch",lines:[line],uses:[source.id]});
          const plain=add({op:"identity",lines:textLines,uses:[source.id],produces:"text",guard:{branch:branch.id,outcome:"text"}});
          const other=add({op:"opaque-transform",lines:[line],uses:[source.id],produces:"text",
            implementation:"UNKNOWN",guard:{branch:branch.id,outcome:"other"}});
          last=add({op:"select",lines:[line],uses:[],produces:"text",
            alternatives:[{outcome:"text",valueFrom:plain.id},{outcome:"other",valueFrom:other.id}]});
          hold(line,"converter-implementation-not-declared");
        }else{
          last=add({op:"input",lines:scopesShared&&textLines.length?textLines:[row.line],uses:[],produces:"text"});
          if(conversions.length>1)hold(row.line,"multiple-conversion-rules");
        }
      }
      const use=last?.produces&&item.expects.includes(last.produces)?[last.id]:[];
      if(item.expects.length&&!use.length)hold(row.line,"input-relationship-not-established");
      if(item.op==="extract"&&last?.produces==="records"&&segments&&use.length&&!use.includes(segments.id))use.unshift(segments.id);
      const n=add({op:item.op,lines:[row.line],uses:use,after:earlier?[earlier.id]:[],
        ...(item.produces?{produces:item.produces}:{}),...(item.format?{format:item.format}:{})});
      earlier=n;
      if(item.op==="segment"&&use.length)segments=n;
      if(item.op==="opaque-step"){hold(row.line,"operation-arguments-and-effects-not-established");last=undefined;broken=true;}
      else if(item.op!=="configure"){last=use.length?n:undefined;broken=broken||!use.length;}
    }
    if(w.steps.length)report.workflows.push(w);
    else hold(sect.line,"no-modeled-steps-in-workflow");
  }
  return report;
}
function input(path:string){
  const fd=openSync(path,"r");
  try{
    const i=fstatSync(fd);
    if(!i.isFile()||i.size>MAX)throw new Error("not a bounded regular file");
    const b=Buffer.alloc(MAX+1);let n=0,k;
    while(n<b.length&&(k=readSync(fd,b,n,b.length-n,n))>0)n+=k;
    if(n>MAX)throw new Error("input too large");
    return new TextDecoder("utf-8",{fatal:true}).decode(b.subarray(0,n));
  }finally{closeSync(fd);}
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url)){
  try{
    if(process.argv.length!==3)throw new Error("usage");
    const g=convertSkill(input(process.argv[2]));
    process.stdout.write(JSON.stringify(g,null,2)+"\n");
    if(g.status==="PARTIAL")process.exitCode=3;
  }catch{process.stderr.write("Usage: node static-skill.ts SKILL.md (local bounded UTF-8 file)\n");process.exitCode=2;}
}
