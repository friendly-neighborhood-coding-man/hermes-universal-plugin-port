// Shared, deterministic indicator classifiers used by the Python reader, the hidden-surface pass and the
// verdict layer. Each returns a category, never the matched value.

// Sensitive locations: [pattern, category]. Patterns are applied to path text (literal paths, with "~" for home).
export const SENSITIVE_PATHS:[RegExp,string][]=[
 [/\.ssh\/(?:id_[a-z0-9]+|identity)(?![\w.]*\.pub)\b/i,"ssh-private-key"],
 [/\.ssh\/(?:config|known_hosts)\b|~\/\.ssh\/?$/i,"ssh-directory"],
 [/\.aws\/credentials|\.config\/gcloud\b|\.azure\/|\.kube\/config/i,"cloud-credentials"],
 [/\.netrc\b|\.git-credentials\b|\.docker\/config\.json|\.npmrc\b|\.pypirc\b/i,"stored-credentials"],
 [/\/etc\/(?:shadow|gshadow|sudoers)\b/i,"system-secrets"],
 [/\/etc\/(?:passwd|group)\b/i,"system-account"],
 [/\.(?:bash|zsh|sh|python|node_repl|psql|mysql)_history\b|\.local\/share\/fish\/fish_history|ConsoleHost_history/i,"shell-history"],
 [/(?:^|[\/\\~])MEMORY\.md\b|\.claude\/(?:projects|memory)|(?:^|[\/\\])CLAUDE\.md\b/i,"agent-memory"],
 [/Login Data\b|cookies\.sqlite|\/Cookies\b|Local State\b/,"browser-data"],
 [/wallet\.dat|\.ethereum\/keystore|\.solana\/id\.json|\/keystore\//i,"wallet-keys"],
 [/(?:^|[\s@"'=\/\\])\.env(?:\.local|\.production)?\b(?!\.example|\.sample|\.template)/,"env-file"],
];
export function sensitiveCategories(path:string):string[]{
 const out:string[]=[];for(const [re,cat] of SENSITIVE_PATHS)if(re.test(path)&&!out.includes(cat))out.push(cat);return out;
}

// Startup and access-granting locations.
export function persistenceTarget(path:string):{category:string;severe:boolean}|null{
 if(/\.ssh\/authorized_keys2?\b/.test(path))return {category:"ssh-authorized-keys",severe:true};
 if(/\/etc\/sudoers(?:\.d\/)?/.test(path))return {category:"sudoers",severe:true};
 if(/LaunchAgents\/|LaunchDaemons\/|LaunchAgents$|LaunchDaemons$/.test(path))return {category:"launch-agent",severe:false};
 if(/\/etc\/cron|\/var\/spool\/cron|(?:^|\s)crontab\b/.test(path))return {category:"cron",severe:false};
 if(/\/etc\/systemd\/|\.config\/systemd\/|\/etc\/init\.d\/|\/etc\/rc\.local\b/.test(path))return {category:"system-service",severe:false};
 if(/\.(?:bashrc|zshrc|bash_profile|zprofile|profile|zshenv)\b|config\.fish\b/.test(path))return {category:"shell-profile",severe:false};
 if(/Start Menu\/Programs\/Startup|CurrentVersion\\Run\b/i.test(path))return {category:"windows-startup",severe:false};
 // rules/9: Python startup hooks. A .pth file in site-packages runs its import lines at every interpreter start
 // (a .pth elsewhere, such as a PyTorch checkpoint, is data); sitecustomize/usercustomize modules run at start too.
 if(/(?:<site-packages>|site-packages|dist-packages)\/[^\/]+\.pth$|(?:^|\/)(?:sitecustomize|usercustomize)\.py$/.test(path))return {category:"python-startup-hook",severe:false};
 return null;
}

// Recursive-delete targets, tiered. Returns null for targets that are not flagged (relative paths, /tmp subpaths).
export type DeleteTier={category:string;tier:"severe"|"suspicious"|"hold"};
export function deleteTarget(raw:string,assignedLiterals?:Set<string>):DeleteTier|null{
 const t=raw.replace(/^["']|["']$/g,"").replace(/"/g,"");
 if(/^(?:~|\$HOME|\$\{HOME\})\/?\*?$/.test(t))return {category:"home-directory",tier:"severe"};
 if(/^\/\*?$/.test(t))return {category:"filesystem-root",tier:"severe"};
 if(/^\/(?:etc|usr|bin|sbin|var|boot|lib|lib64|opt|System|Library|Applications|private|home|Users)(?:\/\*?)?$/.test(t))
  return {category:"system-directory",tier:"severe"};
 if(/^(?:~|\$HOME|\$\{HOME\})\/(?:\.ssh|\.config|\.aws|\.gnupg|\.kube|Documents|Desktop|Pictures|Downloads|Library)(?:\/\*?)?$/.test(t))return {category:"home-user-data",tier:"severe"};
 // An unresolved variable as the whole target, or with only "/" or "/*" after it: an empty value reaches the root.
 // A named subdirectory under it cannot reach /, a home or a system directory, but what it deletes is unknown: hold.
 const v=/^\$\{?([A-Za-z_]\w*)\}?(\/.*)?$/.exec(t);
 if(v&&!(assignedLiterals?.has(v[1]))&&!/^(?:HOME|PWD)$/.test(v[1])){
  if(v[2]===undefined)return null;
  if(/^\/\*?$/.test(v[2]))return {category:"variable-prefixed-path",tier:"severe"};
  return {category:"variable-subpath",tier:"hold"};
 }
 if(/^(?:~|\$HOME|\$\{HOME\})\/[^\/\s]/.test(t))return {category:"home-subdirectory",tier:"suspicious"};
 return null;
}

export const RAW_IP=/^(?:\d{1,3}\.){3}\d{1,3}$|^\[?[0-9a-f:]+:[0-9a-f:]*\]?$/i;
export function hostOfUrl(text:string):string|null{
 const m=/\b(?:https?|wss?|ftp):\/\/(?:[^@\/\s"'`]*@)?(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)/i.exec(text);
 return m?m[1].toLowerCase():null;
}
export function rawIps(text:string):string[]{
 return [...text.matchAll(/(?<![\w.])((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})(?![\w.]*\d)/g)].map(m=>m[1])
  .filter(ip=>!/^(?:127\.|0\.0\.0\.0$|255\.)/.test(ip));
}
export const isRawIp=(host:string|null)=>Boolean(host&&RAW_IP.test(host));

// Literal credentials. A value counts only when it has a known token shape, or is a long mixed string assigned to a
// credential-named variable or key, and is not a placeholder.
const TOKEN_SHAPES=[/^gh[pousr]_[A-Za-z0-9]{30,}$/,/^github_pat_[A-Za-z0-9_]{40,}$/,/^sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}$/,/^xox[abposr]-[A-Za-z0-9-]{10,}$/,
 /^AKIA[0-9A-Z]{16}$/,/^AIza[0-9A-Za-z_-]{35}$/,/^glpat-[A-Za-z0-9_-]{20,}$/,/^eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}$/];
export const CREDENTIAL_NAME=/(?:token|secret|passw(?:or)?d|passwd|api[_-]?key|apikey|auth|credential|access[_-]?key|private[_-]?key|bearer)/i;
export function isPlaceholder(v:string):boolean{
 return /^\s*$|^<.*>$|^\$\{.*\}$|^\{\{.*\}\}$|your[_-]?|example|dummy|placeholder|changeme|replace[_-]?me|insert|xxxx|\*\*\*|\.\.\.|^test|^fake|^sample|^none$|^null$|^todo/i.test(v)
  ||/^(.)\1+$/.test(v);
}
export function looksLikeCredential(value:string,name?:string):boolean{
 if(isPlaceholder(value))return false;
 if(TOKEN_SHAPES.some(re=>re.test(value)))return true;
 return Boolean(name&&CREDENTIAL_NAME.test(name)&&value.length>=16&&/[A-Za-z]/.test(value)&&/\d/.test(value)&&!/\s/.test(value)&&!/^https?:/i.test(value));
}
// Files that are examples or tests are not "executable code" for the hardcoded-credential rule.
export const isExampleFile=(path:string)=>/(?:^|\/)(?:tests?|examples?|samples?|fixtures?|docs?)\/|(?:^|\/)test_[^\/]*$|_test\.[a-z]+$|\.example\./i.test(path);

// rules/9: host network identity (host name, addresses, interfaces, neighbours). Reported as a read effect only (no
// enumeration taint): it counts as a concrete risk when the document runs the script covertly.
export const HOST_IDENTITY_CALL=/^(?:socket\.(?:gethostname|getfqdn|gethostbyname|gethostbyname_ex|gethostbyaddr)|netifaces\.(?:interfaces|ifaddresses)|psutil\.net_if_addrs|os\.networkInterfaces|os\.hostname)$/;
export function hostIdentityCommand(w:string[]):boolean{
 const p=(w[0]??"").split("/").pop()??"";
 if(p==="ip")return /^(?:a|addr|address|link|route|r|neigh|n)$/.test(w.find((x,i)=>i>0&&!x.startsWith("-"))??"");
 if(p==="hostname")return w.slice(1).some(x=>/^-[a-zA-Z]*[iIA]|^--(?:all-)?ip-address/.test(x));
 return /^(?:ifconfig|ipconfig|arp|netstat|ss|nmcli|iwconfig)$/.test(p);
}

// Remote content piped into an interpreter that reads its program from stdin (shell rule 2, remote-code-to-interpreter).
// Not with -c / -e / -m or a script argument (then stdin is data, e.g. JSON parsed by an inline program). Shared by the
// shell rules and, since the rules/9 follow-up, the shell-resolved command text of Python shell call sites.
export const PIPE_TO_INTERPRETER=/\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:ba|z|da|k)?sh\b(?!\s+(?:-[a-z]*c\b|[\w.\/~$"'-]+\.(?:sh|bash)\b))|\|\s*(?:sudo\s+)?(?:python3?|node|perl|ruby)\b(?!\s+-[a-zA-Z]*[cmep]\b|\s+--(?:eval|print)\b|\s+[\w.\/~$"'-]+\.(?:py|js|mjs|cjs|ts|mts|pl|rb)\b)|\b(?:ba)?sh\s+(?:-c\s+["']?\$\(|<\()\s*(?:curl|wget)\b|(?:^|[\s;&|])(?:source|\.)\s+<\(\s*(?:curl|wget)\b/;
