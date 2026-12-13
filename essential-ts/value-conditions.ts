// Prose that states a value together with the condition that governs it.
// Each rule is a narrow sentence shape; anything outside it is left
// unresolved instead of becoming an unconditional port or edge.
import type {PortSection} from "./ports.ts";
import type {DocumentPort,DocumentBinding,Condition} from "./document-ports.ts";

const blocked=/\b(?:or|unless|not|never|except|otherwise|if|may|might|can|optionally|only|when|without)\b/i;
const word="(?!(?:before|after|when|if|for|to|from|and|or|then|unless)\\b)[A-Za-z][\\w-]{0,30}";
const valuePhrase=`${word}(?: ${word}){0,5}`;
const giveStep=new RegExp(`^(?:Return|Output|Show|Present|Produce|Emit|Provide) the (${valuePhrase})(?: before [^,.;]{1,80}?)?(?: (when|if) ([^,.;]{3,80}))?[.]?$`);
const gatedUse=new RegExp(`^(Only after|After|Once) ([^,.;]{3,100}), use the (${valuePhrase}) (?:for|in|as input to|to build) ([^.;]{1,100}?)[.]?$`,"i");
const gateStart=/^(?:Only after|After|Once)\b[^.]{0,200}\buse the\b/i;
const anaphor=new Set(["result","results","output","outputs"]);
const numbered=/^ {0,3}([1-9]\d{0,2})[.)][ \t]+(.{1,500})$/;

const outputTitle=/^(?:outputs?|output format)$/i;
const subject="(?:All commands|Each command|The (?:skill|tool|command|script)|This (?:skill|tool|command|script))";
const outputSentence=new RegExp(`^${subject} (?:outputs?|returns?|produces?|prints?|emits?) ([^.;]{3,120}?)(?: via [A-Za-z][\\w -]{0,40})?[.](?: (.{1,300}))?$`);
const outputLoose=new RegExp(`^${subject}\\b.{0,80}\\b(?:outputs?|returns?|produces?|prints?|emits?)\\b`);
const tailCondition=/\b(?:if|when|unless|only|except|otherwise|optionally)\b/i;
const formats:[RegExp,string][]=[[/^plain[- ]text\b/i,"plain text"],[/^JSONL\b/i,"jsonl"],[/^JSON\b/i,"json"],[/^CSV\b/i,"csv"],[/^Markdown\b/i,"markdown"],[/^YAML\b/i,"yaml"],[/^XML\b/i,"xml"],[/^HTML\b/i,"html"]];

const signature=/^\x60([A-Za-z_][\w.]{0,60})\(([^()\x60]{0,120})\)\s*(?:->|-&gt;|→)\s*([A-Za-z_][\w\[\], .]{0,40}?)\x60$/;
const returnsLine=/^Returns ([^.;]{3,200})[.]?$/;

export function extractProsePorts(sections:PortSection[]){
 const ports:DocumentPort[]=[],bindings:DocumentBinding[]=[],unresolved:{line:number;reason:string}[]=[];
 for(const s of sections){
  if(s.example)continue;
  if(s.role==="workflow"){
   let prev:{n:number;line:number;out?:DocumentPort}|undefined;
   const outs:DocumentPort[]=[];
   for(const r of s.rows){
    if(r.kind!=="line"){prev=undefined;continue;}
    if(!r.text.trim())continue;
    const m=numbered.exec(r.text);
    if(!m){prev=undefined;continue;}
    const n=+m[1],text=m[2].trim();
    const contiguous=prev&&prev.n+1===n?prev:undefined;
    let out:DocumentPort|undefined;
    const g=giveStep.exec(text);
    if(g&&!blocked.test(g[1])&&!(g[3]&&blocked.test(g[3]))){
     out={line:r.line,section:s.line,direction:"out",kind:"workflow-field",value:g[1].toLowerCase(),form:"prose-step",
      ...(g[2]?{condition:{kind:g[2].toLowerCase() as Condition["kind"],text:g[3],line:r.line}}:{})};
     ports.push(out);outs.push(out);
    }else if(g)unresolved.push({line:r.line,reason:"output-condition-not-supported"});
    const u=gatedUse.exec(text);
    if(u&&!blocked.test(u[2])&&!blocked.test(u[3])&&!tailCondition.test(u[4])&&!/\b(?:not|never)\b/i.test(u[4])){
     const condition:Condition={kind:u[1].toLowerCase().replace(" ","-") as Condition["kind"],text:u[2],line:r.line};
     const value=u[3].toLowerCase();
     const use:DocumentPort={line:r.line,section:s.line,direction:"in",kind:"workflow-field",value,form:"prose-step",condition};
     ports.push(use);
     let producer:DocumentPort|undefined,reason="value-provider-not-established";
     if(anaphor.has(value)){
      if(contiguous?.out)producer=contiguous.out;
      else if(outs.length)reason="binding-producer-ambiguous";
     }else{
      const same=outs.filter(o=>o.value===value);
      if(same.length===1)producer=same[0];else if(same.length)reason="binding-producer-ambiguous";
     }
     if(producer){
      const conditions=[producer.condition,condition].filter((c):c is Condition=>Boolean(c));
      bindings.push({value,lines:[producer.line,r.line],conditions});
     }else unresolved.push({line:r.line,reason});
    }else if(gateStart.test(text))unresolved.push({line:r.line,reason:"condition-not-supported"});
    prev={n,line:r.line,out};
   }
  }
  if(outputTitle.test(s.title)){
   for(const r of s.rows){
    if(r.kind!=="line"||!/^\S/.test(r.text))continue;
    const t=r.text.trim();
    if(!outputLoose.test(t)||/\bto stdout\b/i.test(t)||t.endsWith(":"))continue;
    const o=outputSentence.exec(t);
    if(!o||blocked.test(o[1])||(o[2]&&tailCondition.test(o[2]))){unresolved.push({line:r.line,reason:"output-condition-not-supported"});continue;}
    const format=formats.find(([rx])=>rx.test(o[1]))?.[1];
    ports.push({line:r.line,section:s.line,direction:"out",kind:"workflow-field",value:o[1],form:"output-prose",...(format?{format}:{})});
   }
  }
  const sig=signature.exec(s.title);
  if(sig){
   const first=s.rows.find(r=>r.kind!=="line"||r.text.trim());
   const ret=first?.kind==="line"?returnsLine.exec(first.text.trim()):null;
   if(ret&&!blocked.test(ret[1])&&!/\bNone\b/.test(ret[1]))
    ports.push({line:first!.line,section:s.line,direction:"out",kind:"workflow-field",value:ret[1],name:sig[1],format:sig[3].trim().toLowerCase(),form:"api-return"});
   else if(ret)unresolved.push({line:first!.line,reason:"output-condition-not-supported"});
  }
 }
 return {ports,bindings,unresolved};
}
