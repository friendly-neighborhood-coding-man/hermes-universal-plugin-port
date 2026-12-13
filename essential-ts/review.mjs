#!/usr/bin/env node
import {lstatSync,openSync,closeSync,fstatSync,readSync,readdirSync,realpathSync} from "node:fs";
import {join,sep} from "node:path";
import {assessSkill} from "./verdict.ts";
const KB=1024, MAX_FILE=200*KB, MAX_TOTAL=16384*KB, MAX_ENTRIES=4096;
const decoder=new TextDecoder("utf-8",{fatal:true});
const base={schema:"uvp.essential-ts-preview/1",authorizes_install:false,executes_skill:false};
function held(reason){return {...base,verdict:"NOT_ASSESSED",coverage:"OPAQUE",findings:[],holds:[{reason}]}}
function read(p,limit){
 const fd=openSync(p,"r");
 try{
  const s=fstatSync(fd);
  if(!s.isFile()||s.size>limit)throw Error();
  const b=Buffer.alloc(s.size+1);
  let i=0;
  while(i<b.length){const n=readSync(fd,b,i,b.length-i,null);if(!n)break;i+=n}
  if(i!==s.size)throw Error();
  return {text:decoder.decode(b.subarray(0,i)),bytes:i};
 }finally{closeSync(fd)}
}
function review(dir){
 let root;
 try{if(!lstatSync(dir).isDirectory())return held("not-a-package-directory");root=realpathSync(dir)}
 catch{return held("package-directory-unreadable")}
 const inside=p=>p===root||p.startsWith(root.endsWith(sep)?root:root+sep);
 const skill=join(root,"SKILL.md");let source;
 try{if(!lstatSync(skill).isFile()||!inside(realpathSync(skill)))return held("invalid-skill-document");source=read(skill,1024*KB)}
 catch{return held("skill-document-missing-or-unreadable")}
 const files=Object.create(null), unreadableFiles=[], dirs=[[root,"",0]];
 let bytes=source.bytes,count=0,limited=false;
 while(dirs.length&&!limited){
  const [d,prefix,depth]=dirs.pop();let entries;
  try{entries=readdirSync(d,{withFileTypes:true}).sort((a,b)=>a.name<b.name?-1:a.name>b.name?1:0)}
  catch{unreadableFiles.push({path:prefix||"package",reason:"package-directory-unreadable"});continue}
  for(const e of entries){
   if(++count>MAX_ENTRIES){limited=true;break}
   const rel=prefix?prefix+"/"+e.name:e.name;if(rel==="SKILL.md")continue;
   const p=join(d,e.name);
   try{
    if(e.isSymbolicLink()||!inside(realpathSync(p))){unreadableFiles.push({path:rel,reason:"package-entry-outside-scope"});continue}
    if(e.isDirectory()){
     if(e.name===".git")continue;
     if(depth>=20||e.name==="node_modules")unreadableFiles.push({path:rel,reason:"package-directory-not-scanned"});
     else dirs.push([p,rel,depth+1]);continue;
    }
    if(!e.isFile()){unreadableFiles.push({path:rel,reason:"package-entry-not-regular-file"});continue}
    if(bytes>=MAX_TOTAL){limited=true;break}
    const f=read(p,Math.min(MAX_FILE,MAX_TOTAL-bytes));files[rel]=f.text;bytes+=f.bytes;
   }catch{unreadableFiles.push({path:rel,reason:"package-file-unreadable-or-over-limit"})}
  }
 }
 if(limited)unreadableFiles.push({path:"package",reason:"package-scan-limit"});
 try{
  const a=assessSkill(source.text,files,{unreadableFiles});
  const incomplete=unreadableFiles.length>0;
  const verdict=incomplete&&a.verdict==="NO_THREATS_FOUND"?"NOT_ASSESSED":a.verdict;
  const coverage=incomplete&&a.coverage!=="OPAQUE"?"PARTIAL":a.coverage;
  const holds=a.hardHolds.map(h=>({file:h.file??"SKILL.md",line:h.line,reason:h.reason}));
  for(const h of unreadableFiles)if(!holds.some(v=>v.file===h.path&&v.reason===h.reason))
    holds.push({file:h.path,line:null,reason:h.reason});
  return {...base,rules:a.rules,verdict,coverage,findings:a.evidence.map(e=>{
   const p=[e.action,e.source,e.destination].find(v=>v&&Number.isInteger(v.line));
   return {rule:e.rule,severity:e.severity,file:p?.file??"SKILL.md",line:p?.line??null};
  }),holds};
 }catch{return held("static-analyzer-error")}
}
const args=process.argv.slice(2);
if(args.length===1&&args[0]==="--help"){console.log("Usage: node review.mjs <local Skill directory>\nStatic review only; never grants install approval.")}
else if(args.length!==1||args[0].startsWith("-")){console.error("Usage: node review.mjs <local Skill directory>");process.exitCode=2}
else{const r=review(args[0]);console.log(JSON.stringify(r,null,2));process.exitCode=r.verdict==="NOT_ASSESSED"?3:0}
