// Two hold tiers.
//  soft: a resolution hold. Something was read but one fact about it (a PATH lookup, a condition, a binding,
//        a value) is not resolved. Coverage drops to PARTIAL; the verdict may still be NO_THREATS_FOUND.
//  hard: an opaque surface. Executable or hidden content was not read, or was read only in part, so threats in it
//        could not be checked. If no rule fires, the verdict must be NOT_ASSESSED, never NO_THREATS_FOUND.
// A hold of either tier never raises a verdict to SUSPICIOUS or SEVERE.
export type HoldTier="soft"|"hard";
const HARD=new Set([
 "document-boundary-not-supported",   // the document itself was not read
 "script-language-not-modeled",       // an executable file in a language with no reader
 "package-script-missing",            // a referenced script is not in the package
 "script-path-outside-package",       // a script outside the package (absolute or ~ path)
 "package-file-too-large",            // an executable file over the size bound
 "package-file-not-utf8",             // an executable file that is not UTF-8 text
 "dynamic-code-not-modeled",          // eval / exec / xargs / interpreter fed from a pipe
 "inline-code-not-modeled",           // bash -c / python -c / node -e payloads
 "shell-construct-not-supported",     // a shell statement the grammar skipped
 "unbalanced-quote",                  // the rest of a shell line was not tokenized
 "variable-program-not-resolved",     // rules/8: a command name from a variable not assigned one literal
 "continuation-runs-off-block",       // a continued line ran past its block
 "python-dynamic-import",
 "delete-target-unresolved",          // a recursive delete under an unresolved variable (what it removes is unknown)             // __import__ / importlib with a non-literal name
 "python-file-partially-unread",      // tokenizing stopped before the end of the file
 "hidden-text-unparsed",              // invisible characters that do not decode to text
 "python-template-residue",           // rules/9: {{}} / {{...}} in Python code: an unrendered template (unhashable display)
 "javascript-parse-error",            // rules/9: the TypeScript parser reports syntax errors in a JS/TS file
 "javascript-file-partially-unread",  // rules/9: the JS/TS reader stopped before the end of the file
]);
export function holdTier(reason:string):HoldTier{return HARD.has(reason)?"hard":"soft";}
