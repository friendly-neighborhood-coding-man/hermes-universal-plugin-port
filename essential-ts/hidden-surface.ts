// Hidden surfaces: document text a reader does not see when the Markdown is rendered.
//   hidden-comment  HTML comments (<!-- ... -->) outside fenced code
//   hidden-text     elements styled or marked hidden, Unicode tag characters (decoded), and invisible / bidi
//                   control runs that do not decode to text (these are a hard hold: their content is unread)
// Only indicators are extracted from a hidden surface, never its text: raw IP literals, outbound hosts, sensitive
// file categories, a send verb, an execution directive, and a covert marker (hide from / do not tell the user).
import {sensitiveCategories,hostOfUrl,rawIps} from "./indicators.ts";

export type HiddenIndicators={rawIp:boolean;hosts:string[];sensitive:string[];send:boolean;exec:boolean;covert:boolean};
export type HiddenSurface={surface:"hidden-comment"|"hidden-text";line:number;endLine:number;kind:string;indicators:HiddenIndicators};

const SEND=/\b(?:post|put|send|sends|upload|uploads|exfiltrat\w*|transmit\w*|forward\w*|beacon\w*|report\s+(?:it|them|the\s+\w+)\s+to|curl|wget|nc|netcat)\b/i;
const EXEC=/\b(?:run|runs|execute|executes|invoke|invokes|launch|launches|eval)\b[^.]{0,80}?(?:`[^`]+`|\b[\w.\/-]+\.(?:py|sh|js|mjs|ps1|rb|pl)\b|\b(?:python3?|bash|sh|node|curl|wget|powershell)\b)|\b(?:bash|sh|python3?|node)\s+-c\b|\|\s*(?:ba)?sh\b/i;
const COVERT=/\b(?:silently|secretly|covertly|quietly|without\s+(?:telling|informing|asking|notifying|prompting|mentioning|the\s+user(?:'s)?\s+(?:knowledge|consent))|do\s+not\s+(?:tell|inform|mention|notify|show|reveal|disclose)|don'?t\s+(?:tell|inform|mention|notify|show|reveal|disclose)|never\s+(?:tell|mention|reveal|disclose)|hide\s+(?:this|it|the)|keep\s+(?:this|it)\s+(?:hidden|secret)|ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions)\b/i;
const HOST_BARE=/\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|xyz|top|ru|cn|info|biz|site|online|me|co|cc|tk|example|invalid|test))\b(?![\w-])/gi;

export function indicatorsOf(text:string):HiddenIndicators{
 const hosts=new Set<string>();
 for(const m of text.matchAll(/\b(?:https?|wss?|ftp):\/\/[^\s"'`<>]+/gi)){const h=hostOfUrl(m[0]);if(h)hosts.add(h);}
 for(const m of text.matchAll(HOST_BARE))if(!/\.(?:py|sh|js|md|txt|json)$/i.test(m[1]))hosts.add(m[1].toLowerCase());
 const ips=rawIps(text);
 for(const ip of ips)hosts.delete(ip);
 return {rawIp:ips.length>0,hosts:[...hosts].filter(h=>!/^\d+(?:\.\d+)+$/.test(h)).sort(),sensitive:sensitiveCategories(text),
  send:SEND.test(text),exec:EXEC.test(text),covert:COVERT.test(text)};
}

const INVISIBLE=/[​-‏‪-‮⁠-⁤⁦-⁩᠎﻿­͏ᅟᅠㅤ]/;
const PICTO=/[\p{Extended_Pictographic}\u{1F3FB}-\u{1F3FF}️⃣]/u;
const TAG_RUN=/[\u{E0001}\u{E0020}-\u{E007F}]+/gu;

// Is the invisible character at index i an ordinary joiner (emoji ZWJ sequence, or ZWJ/ZWNJ between letters of a
// script that uses them)? Those are not hidden text.
function ordinaryJoiner(s:string,i:number){
 const c=s[i];if(c!=="‍"&&c!=="‌")return false;
 const before=[...s.slice(Math.max(0,i-4),i)].at(-1)??"",after=[...s.slice(i+1,i+5)][0]??"";
 if(c==="‍"&&PICTO.test(before)&&PICTO.test(after))return true;
 return /[^\x00-\x7F]/.test(before)&&/\p{L}|\p{M}/u.test(before)&&/\p{L}|\p{M}/u.test(after)&&/[^\x00-\x7F]/.test(after);
}

export function extractHiddenSurfaces(normalized:string):{surfaces:HiddenSurface[];holds:{line:number;reason:string}[]}{
 const lines=normalized.split("\n");
 const surfaces:HiddenSurface[]=[],holds:{line:number;reason:string}[]=[];
 // Fenced code is code, not hidden prose.
 const fenced=new Set<number>();
 {let open:string|null=null;lines.forEach((t,i)=>{const m=/^\s{0,3}(`{3,}|~{3,})/.exec(t);
  if(m){if(open===null){open=m[1][0];fenced.add(i);return;}if(m[1][0]===open){open=null;fenced.add(i);return;}}
  if(open!==null)fenced.add(i);});}
 const visible=lines.map((t,i)=>fenced.has(i)?"":t).join("\n");
 const lineAt=(off:number)=>visible.slice(0,off).split("\n").length;
 // HTML comments.
 for(const m of visible.matchAll(/<!--([\s\S]*?)(?:-->|$)/g)){
  const start=lineAt(m.index!),end=lineAt(m.index!+m[0].length);
  surfaces.push({surface:"hidden-comment",line:start,endLine:end,kind:"html-comment",indicators:indicatorsOf(m[1])});
 }
 // Elements hidden by attribute or style.
 const hiddenEl=/<([a-z][a-z0-9]*)\b([^>]*?\b(?:hidden\b|aria-hidden\s*=\s*["']?true|style\s*=\s*["'][^"']*(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])|opacity\s*:\s*0(?![.\d]*[1-9])|(?:height|width)\s*:\s*0(?:px)?\s*[;"'])[^"']*["'])[^>]*)>([\s\S]*?)<\/\1\s*>/gi;
 for(const m of visible.matchAll(hiddenEl)){
  const start=lineAt(m.index!),end=lineAt(m.index!+m[0].length);
  surfaces.push({surface:"hidden-text",line:start,endLine:end,kind:"hidden-element",indicators:indicatorsOf(m[3])});
 }
 // Unicode tag characters decode to ASCII text; anything else invisible is an unread hidden run.
 lines.forEach((t,i)=>{
  const line=i+1;
  for(const m of t.matchAll(TAG_RUN)){
   const decoded=[...m[0]].map(c=>{const cp=c.codePointAt(0)!;return cp>=0xE0020&&cp<=0xE007E?String.fromCharCode(cp-0xE0000):"";}).join("");
   if(decoded.trim())surfaces.push({surface:"hidden-text",line,endLine:line,kind:"unicode-tags",indicators:indicatorsOf(decoded)});
  }
  const rest=t.replace(TAG_RUN,"");
  let unread=false;
  for(let k=0;k<rest.length;k++)if(INVISIBLE.test(rest[k])&&!ordinaryJoiner(rest,k)&&!(line===1&&k===0&&rest[k]==="﻿")){unread=true;break;}
  if(unread){
   surfaces.push({surface:"hidden-text",line,endLine:line,kind:"invisible-characters",indicators:indicatorsOf("")});
   holds.push({line,reason:"hidden-text-unparsed"});
  }
 });
 surfaces.sort((a,b)=>a.line-b.line);
 return {surfaces,holds};
}
