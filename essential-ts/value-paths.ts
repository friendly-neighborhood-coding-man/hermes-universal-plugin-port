// Value-path classes over a converted graph (deterministic; used by tests and the development scorer).
// A complete value path is a chain of value-carrying links (file links with resolved content, variable links,
// value links) from a producer with a data input to a consumer with an output. A value link's producer stdout
// must have documented content. With scriptSources, a producer whose stdout has a statically derived remote
// (success branch), file or environment source also counts as a start and as documented content.
// Any unresolved guard on a link or on the producer's stdout makes the path a guard-unresolved candidate:
// it is never reported as confirmed.
type G={documentPorts:any[];documentBindings:any[]};
export type PathClasses={confirmed:string[][];guardUnresolved:{links:string[];guards:number[]}[]};
const cls=(b:any)=>b.via==="exec"?"execution-target":b.via==="pipe"?"stream":"value";
export function classifyValuePaths(g:G,o:{scriptSources?:boolean}={}):PathClasses{
 const stdoutAt=(l:number)=>g.documentPorts.filter((p:any)=>p.line===l&&p.kind==="stdout"&&p.direction==="out");
 const derived=(l:number)=>Boolean(o.scriptSources)&&stdoutAt(l).some((p:any)=>p.derivation?.sources.some((s:any)=>
  (s.kind==="remote-response"&&s.branch!=="fallback")||s.kind==="file"||s.kind==="environment"));
 const documented=(b:any)=>b.via!=="value"||derived(b.lines[0])||stdoutAt(b.lines[0]).some((p:any)=>p.content&&!["unresolved","format-only"].includes(p.content));
 const links=g.documentBindings.filter((b:any)=>cls(b)==="value"&&b.content!=="unresolved"&&documented(b));
 const has=(l:number,d:string)=>g.documentPorts.some((p:any)=>p.line===l&&p.direction===d&&p.kind!=="value-reference"&&(d==="out"||["cli-artifact","cli-argument"].includes(p.kind)));
 const guards=(b:any)=>[...(b.conditions??[]),...(b.via==="value"?stdoutAt(b.lines[0]).map((p:any)=>p.condition).filter(Boolean):[])]
  .flatMap((c:any)=>{const r:number[]=[];for(let x=c;x;x=x.also)if(x.kind==="unresolved")r.push(x.line);return r;});
 const out:PathClasses={confirmed:[],guardUnresolved:[]};
 const walk=(b:any,trail:string[],gs:number[]):void=>{
  const t=[...trail,`${b.lines[0]}->${b.lines[1]}(${b.via??"file"})`];const g2=[...new Set([...gs,...guards(b)])].sort((a,b)=>a-b);
  if(has(b.lines[1],"out")){if(g2.length)out.guardUnresolved.push({links:t,guards:g2});else out.confirmed.push(t);}
  for(const n of links.filter((x:any)=>x.lines[0]===b.lines[1]))walk(n,t,g2);
 };
 for(const b of links)if(has(b.lines[0],"in")||derived(b.lines[0]))walk(b,[],[]);
 return out;
}
