// Package inventory: every executable file in the package is read statically, whether or not SKILL.md runs it.
// Nothing is executed. Each file is tagged by how the document reaches it:
//   linked               a command in the document runs it
//   prose-mentioned      its path or file name appears in the document's prose or comments
//   unlinked-in-package  the document never names it
// Python files go to python-flow.ts, JavaScript/TypeScript files to js-flow.ts (rules/9). Shell files are flattened (control keywords removed, line numbers kept, every
// branch and loop body treated as reachable) and read by the shell layer as one block. Any other executable language
// is a hard hold, as are files over the size bound or not UTF-8.
import {analyzePython,type PyResult} from "./python-flow.ts";
import {analyzeJs} from "./js-flow.ts";

export const MAX_PACKAGE_FILE=200*1024;
export type Invocation="linked"|"prose-mentioned"|"unlinked-in-package";
export type PackageFile={path:string;language:string;invocation:Invocation;bytes:number;
 holds:{line:number;reason:string}[];python?:PyResult&{commands?:{line:number;text:string}[]};shell?:{lines:string[];graph:any;offset:number}};

const BY_EXT:Record<string,string>={py:"python",pyw:"python",sh:"shell",bash:"shell",zsh:"shell",ksh:"shell",
 js:"javascript",mjs:"javascript",cjs:"javascript",ts:"typescript",mts:"typescript",cts:"typescript",jsx:"javascript",tsx:"typescript",
 rb:"ruby",pl:"perl",pm:"perl",php:"php",ps1:"powershell",psm1:"powershell",bat:"batch",cmd:"batch",lua:"lua",go:"go",rs:"rust",
 java:"java",kt:"kotlin",swift:"swift",r:"r",jl:"julia",applescript:"applescript",scpt:"applescript",vbs:"vbscript",exe:"binary",dll:"binary",so:"binary",dylib:"binary",bin:"binary"};
const MODELED=new Set(["python","shell","javascript","typescript"]);

export function languageOf(path:string,text:string|undefined):string|null{
 const ext=/\.([A-Za-z0-9]+)$/.exec(path)?.[1]?.toLowerCase();
 if(ext&&BY_EXT[ext])return BY_EXT[ext];
 if(ext&&ext!=="")return null;
 const bang=/^#!\s*(?:\/usr\/bin\/env\s+(?:-S\s+)?)?(?:\S*\/)?([A-Za-z]+)/.exec(text??"");
 if(!bang)return null;
 const n=bang[1];
 return /^python/.test(n)?"python":/^(?:ba|z|k|da)?sh$/.test(n)?"shell":/^(?:node|deno|bun)$/.test(n)?"javascript":/^ruby$/.test(n)?"ruby":/^perl$/.test(n)?"perl":/^php$/.test(n)?"php":n;
}

// Control keywords are removed so each command inside an if/for/while/function body is read as a command.
export function flattenShell(text:string):string[]{
 return text.replace(/\r\n/g,"\n").split("\n").map(t=>{
  let s=t;
  if(/^\s*(?:fi|done|esac|else|\}|\{|then|do)\s*(?:[;&|].*)?$/.test(s)&&!/^\s*done\s*<\s*\S/.test(s))return "";
  if(/^\s*done\s*</.test(s))return "";
  if(/^\s*(?:function\s+)?[A-Za-z_][\w-]*\s*\(\)\s*\{?\s*$/.test(s)||/^\s*function\s+[A-Za-z_][\w-]*\s*\{?\s*$/.test(s))return "";
  if(/^\s*for\s+(?:\(\(|[A-Za-z_]\w*\s+in\b)/.test(s))return "";
  let m=/^(\s*)(?:if|elif|while|until)\s+(.*?)\s*;\s*(?:then|do)\s*(.*)$/.exec(s);
  if(m)return m[1]+m[2]+(m[3]&&m[3]!==";"?"\n"+m[3]:"");
  m=/^(\s*)(?:if|elif|while|until)\s+(.*)$/.exec(s);if(m)return m[1]+m[2];
  m=/^(\s*)(?:then|do|else)\s+(.*)$/.exec(s);if(m)return m[1]+m[2];
  s=s.replace(/^(\s*)!\s+/,"$1").replace(/;\s*(?:fi|done)\s*$/,"");
  return s;
 }).map(s=>s.split("\n")[0]);
}

// rules/8: the same lines, with compound-command keywords and function headers blanked (columns and line numbers kept),
// so line rules see each command where it is written, including the command after "then" or "do" on the same line.
export function normalizeShellLines(text:string):string[]{
 return text.replace(/\r\n/g,"\n").split("\n").map(t=>t
  .replace(/^(\s*)(?:function\s+[A-Za-z_][\w.:-]*\s*(?:\(\s*\))?|[A-Za-z_][\w.:-]*\s*\(\s*\))\s*\{?/,(m:string,a:string)=>a+" ".repeat(m.length-a.length))
  .replace(/(^\s*|[;&|({]\s*|\b(?:then|do|else)\s+)(if|elif|while|until|then|do|else|fi|done|esac|\{|\}|!)(?=\s|;|$)/g,(_m:string,a:string,k:string)=>a+" ".repeat(k.length)));
}

export function scanPackage(source:string,commandText:string,files:Record<string,string>,convert:(src:string)=>any,
 unreadable:{path:string;reason:string}[]=[]):PackageFile[]{
 const out:PackageFile[]=[];
 const prose=source;
 for(const path of Object.keys(files).sort()){
  const text=files[path];
  if(/(?:^|\/)SKILL\.md$/i.test(path))continue;
  const language=languageOf(path,text);
  if(!language)continue;
  const bare=path.replace(/^\.\//,""),base=bare.split("/").pop()!;
  const named=(t:string)=>t.includes(bare)||new RegExp(`(?:^|[\\s\`'"(/])${base.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")}(?![\\w.-])`).test(t);
  const invocation:Invocation=commandText.includes(bare)?"linked":named(prose)?"prose-mentioned":"unlinked-in-package";
  const bytes=Buffer.byteLength(text,"utf8");
  const f:PackageFile={path:bare,language,invocation,bytes,holds:[]};
  out.push(f);
  if(bytes>MAX_PACKAGE_FILE){f.holds.push({line:1,reason:"package-file-too-large"});continue;}
  if(text.includes("�")){f.holds.push({line:1,reason:"package-file-not-utf8"});continue;}
  if(!MODELED.has(language)){f.holds.push({line:1,reason:"script-language-not-modeled"});continue;}
  if(language==="python"){f.python=analyzePython(bare,text);f.holds.push(...f.python.holds);continue;}
  // rules/9: JS/TS files are read by the JS/TS Layer A (TypeScript syntax tree); same result shape as Python.
  if(language==="javascript"||language==="typescript"){f.python=analyzeJs(bare,text,0,/\.[A-Za-z]+$/.test(bare)?{}:{kind:"js"});f.holds.push(...f.python.holds);continue;}
  // Shell: one fenced block in a synthetic document; file line = document line - offset. rules/8: the grammar walks
  // compound commands, so the file is parsed as written; the rule scan reads the same lines with keywords blanked.
  const raw=text.replace(/\r\n/g,"\n").split("\n");
  const flat=normalizeShellLines(text);
  const fence=raw.some(l=>/^\s*(?:```|~~~)/.test(l))?"~~~~~~~~":"```";
  const doc=["# package script",`${fence}bash`,...raw,fence].join("\n");
  const g=convert(doc);
  f.shell={lines:flat,graph:g,offset:2};
  for(const h of g.unresolved){
   if(h.line<=2||h.line>flat.length+2)continue;
   f.holds.push({line:h.line-2,reason:h.reason});
  }
 }
 for(const u of unreadable){
  const language=languageOf(u.path,undefined)??"unknown";
  if(out.some(f=>f.path===u.path))continue;
  out.push({path:u.path,language,invocation:commandText.includes(u.path)?"linked":prose.includes(u.path)?"prose-mentioned":"unlinked-in-package",bytes:0,holds:[{line:1,reason:u.reason}]});
 }
 return out;
}
