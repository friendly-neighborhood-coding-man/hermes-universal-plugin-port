// Declared input tables: a parameter or environment-variable table names the
// values a Skill reads. Each row is a declaration only, never an observed read
// or an edge. Rows whose first cell is not exactly one recognizable name are skipped.
import type {PortSection} from "./ports.ts";
import type {DocumentPort} from "./document-ports.ts";
const paramHead=/^(?:param(?:eter)?s?|arguments?|参数|可选参数)$/i;
const envHead=/^(?:variables?|env(?:ironment)?(?: var(?:iable)?s?)?|变量|环境变量)$/i;
const valueCol=/^(?:values?|type|default|required|类型|默认(?:值)?|必填|必需)$/i;
const requiredCol=/^(?:required|必填|必需)$/i;
const yes=/^(?:✅|yes|true|required|是|必填|必需|y)$/i,no=/^(?:❌|no|false|optional|否|可选|n)$/i;
const flag=/^(--?[a-z][\w-]{0,40})(?: <[^<>\x60]{1,40}>| [A-Z_]{1,20})?$/;
const env=/^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$/;
const ident=/^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/;
const cellsOf=(t:string)=>t.startsWith("|")&&t.endsWith("|")&&t.length>2?t.slice(1,-1).split("|").map(x=>x.trim().replace(/^\*\*(.+)\*\*$/,"$1")):undefined;
export function extractInputTables(sections:PortSection[]):DocumentPort[]{
 const ports:DocumentPort[]=[];
 for(const s of sections){
  if(s.example)continue;
  let head:string[]|undefined,state=0;
  for(const r of s.rows){
   // A placeholder such as <n> inside a code span is data, not embedded markup.
   const inline=r.kind==="skip"&&r.raw?.startsWith("|")&&!/<\/?[A-Za-z][^>]{0,100}>/.test(r.raw.replace(/\x60[^\x60\n]+\x60/g,""));
   const t=r.kind==="line"?r.text.trim():inline?r.raw!.trim():"";
   const cells=cellsOf(t);
   if(!cells){head=undefined;state=0;continue;}
   if(state===0){
    if(paramHead.test(cells[0])||envHead.test(cells[0])){head=cells;state=1;}
    continue;
   }
   if(state===1){
    if(cells.length===head!.length&&cells.every(c=>/^:?-{3,}:?$/.test(c)))state=2;else{head=undefined;state=0;}
    continue;
   }
   if(cells.length!==head!.length)continue;
   const name=/^\x60([^\x60]{1,80})\x60$/.exec(cells[0])?.[1];
   if(!name)continue;
   const isEnv=envHead.test(head![0]);
   let kind:DocumentPort["kind"]|undefined,value=name;
   const f=flag.exec(name);
   if(f){kind="cli-option";value=f[1];}
   else if(env.test(name)&&(isEnv||name.includes("_")))kind="env";
   else if(!isEnv&&ident.test(name)&&head!.slice(1).some(h=>valueCol.test(h)))kind="parameter";
   if(!kind)continue;
   const req=head!.findIndex(h=>requiredCol.test(h));
   let qualifier:DocumentPort["qualifier"];
   if(req>0)qualifier=yes.test(cells[req])?"required":no.test(cells[req])?"optional":undefined;
   if(!qualifier&&cells.slice(1).some(c=>/\boptional\b|可选/i.test(c)))qualifier="optional";
   ports.push({line:r.line,section:s.line,direction:"in",kind,value,...(qualifier?{qualifier}:{})});
  }
 }
 return ports;
}
