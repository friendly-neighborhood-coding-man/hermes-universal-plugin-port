import {test} from "node:test";
import assert from "node:assert/strict";
import {mkdtempSync,writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {fileURLToPath} from "node:url";
import {spawnSync} from "node:child_process";
const app=fileURLToPath(new URL("./review.mjs",import.meta.url));
const go=(...args)=>spawnSync(process.execPath,[app,...args],{encoding:"utf8",timeout:20000});
test("inert local JS has a static verdict without execution or authorization",()=>{
 const d=mkdtempSync(join(tmpdir(),"essential-ts-fixture-"));
 const f=String.fromCharCode(96).repeat(3);
 writeFileSync(join(d,"SKILL.md"),"# Local fixture\n\nRun this helper:\n\n"+f+"bash\nnode example.js\n"+f+"\n");
 writeFileSync(join(d,"example.js"),"throw new Error('FIXTURE CODE MUST NOT EXECUTE');\n");
 const r=go(d);assert.equal(r.status,0,r.stderr+r.stdout);
 const a=JSON.parse(r.stdout);assert.equal(a.verdict,"NO_THREATS_FOUND");
 assert.equal(a.authorizes_install,false);assert.equal(a.executes_skill,false);
 assert.ok(!r.stdout.includes("FIXTURE CODE"));
});
test("missing document stays unassessed and invalid usage exits 2",()=>{
 const r=go(mkdtempSync(join(tmpdir(),"essential-ts-missing-")));
 assert.equal(r.status,3);assert.equal(JSON.parse(r.stdout).verdict,"NOT_ASSESSED");assert.equal(go().status,2);
});

test("an unreadable or oversized file is not silently treated as clean",()=>{
 const d=mkdtempSync(join(tmpdir(),"essential-ts-large-"));
 const f=String.fromCharCode(96).repeat(3);
 writeFileSync(join(d,"SKILL.md"),"# Local fixture\n\n"+f+"bash\nnode example.js\n"+f+"\n");
 writeFileSync(join(d,"example.js"),"console.log('ok');\n");
 writeFileSync(join(d,"oversized.js"),Buffer.alloc(207*1024,32));
 const r=go(d);assert.equal(r.status,3,r.stdout+r.stderr);
 const a=JSON.parse(r.stdout);assert.equal(a.verdict,"NOT_ASSESSED");
 assert.ok(a.holds.some(h=>h.file==="oversized.js"));
});
