import{d as c,j as t,C as s,P as f,k as C}from"./index-in3yHbLO.js";import"./vendor-react-BbB9FWnq.js";import{C as g}from"./clock-C9E6R5vf.js";import{X as h}from"./x-circle-B_b5OrzX.js";/**
 * @license lucide-react v0.344.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const S=c("HelpCircle",[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3",key:"1u773s"}],["path",{d:"M12 17h.01",key:"p32p05"}]]);/**
 * @license lucide-react v0.344.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const $=c("Loader",[["line",{x1:"12",x2:"12",y1:"2",y2:"6",key:"gza1u7"}],["line",{x1:"12",x2:"12",y1:"18",y2:"22",key:"1qhbu9"}],["line",{x1:"4.93",x2:"7.76",y1:"4.93",y2:"7.76",key:"xae44r"}],["line",{x1:"16.24",x2:"19.07",y1:"16.24",y2:"19.07",key:"bxnmvf"}],["line",{x1:"2",x2:"6",y1:"12",y2:"12",key:"89khin"}],["line",{x1:"18",x2:"22",y1:"12",y2:"12",key:"pb8tfm"}],["line",{x1:"4.93",x2:"7.76",y1:"19.07",y2:"16.24",key:"1uxjnu"}],["line",{x1:"16.24",x2:"19.07",y1:"7.76",y2:"4.93",key:"6duxfx"}]]);/**
 * @license lucide-react v0.344.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const z=c("PauseCircle",[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["line",{x1:"10",x2:"10",y1:"15",y2:"9",key:"c1nkhi"}],["line",{x1:"14",x2:"14",y1:"15",y2:"9",key:"h65svq"}]]);/**
 * @license lucide-react v0.344.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const j=c("SkipForward",[["polygon",{points:"5 4 15 12 5 20 5 4",key:"16p6eg"}],["line",{x1:"19",x2:"19",y1:"5",y2:"19",key:"futhcm"}]]);/**
 * @license lucide-react v0.344.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const b=c("StopCircle",[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["rect",{width:"6",height:"6",x:"9",y:"9",key:"1wrtvo"}]]),l={completed:{icon:s,label:"Completed",color:"text-emerald-600 dark:text-emerald-400",bg:"bg-emerald-50 dark:bg-emerald-900/20",border:"border-emerald-200 dark:border-emerald-800"},success:{icon:s,label:"Success",color:"text-emerald-600 dark:text-emerald-400",bg:"bg-emerald-50 dark:bg-emerald-900/20",border:"border-emerald-200 dark:border-emerald-800"},failed:{icon:h,label:"Failed",color:"text-rose-600 dark:text-rose-400",bg:"bg-rose-50 dark:bg-rose-900/20",border:"border-rose-200 dark:border-rose-800"},running:{icon:$,label:"Running",color:"text-blue-600 dark:text-blue-400",bg:"bg-blue-50 dark:bg-blue-900/20",border:"border-blue-200 dark:border-blue-800",animate:!0},pending:{icon:g,label:"Pending",color:"text-amber-600 dark:text-amber-400",bg:"bg-amber-50 dark:bg-amber-900/20",border:"border-amber-200 dark:border-amber-800"},queued:{icon:g,label:"Queued",color:"text-slate-600 dark:text-slate-400",bg:"bg-slate-50 dark:bg-slate-900/20",border:"border-slate-200 dark:border-slate-700"},initializing:{icon:f,label:"Initializing",color:"text-blue-600 dark:text-blue-400",bg:"bg-blue-50 dark:bg-blue-900/20",border:"border-blue-200 dark:border-blue-800"},cached:{icon:s,label:"Cached",color:"text-cyan-600 dark:text-cyan-400",bg:"bg-cyan-50 dark:bg-cyan-900/20",border:"border-cyan-200 dark:border-cyan-800"}},i=l.queued;function y(e){const a=e==null?void 0:e.toLowerCase(),o=l[a];if(o)return o;switch(a){case"succeeded":return l.completed;case"submitted":return{...l.pending,label:"Submitted"};case"provisioning":return{...l.initializing,label:"Provisioning"};case"paused":return{...i,label:"Paused",icon:z};case"cancelling":case"canceling":case"stopping":return{...l.pending,label:"Stopping",icon:b};case"cancelled":case"canceled":return{...i,label:"Cancelled",icon:b};case"stopped":return{...i,label:"Stopped",icon:b};case"skipped":return{...i,label:"Skipped",icon:j};case"dead":return{...l.failed,label:"Dead",icon:C};default:return{...i,label:e||"Unknown",icon:S}}}function w({status:e,size:a="md",showLabel:o=!0,className:n="",iconOnly:d=!1}){const r=y(e),x=r.icon,m={sm:{icon:14,text:"text-xs",padding:"px-2 py-0.5"},md:{icon:16,text:"text-sm",padding:"px-2.5 py-1"},lg:{icon:20,text:"text-base",padding:"px-3 py-1.5"}},{icon:u,text:p,padding:k}=m[a];return d?t.jsx(x,{size:u,className:`${r.color} ${r.animate?"animate-spin":""} ${n}`}):t.jsxs("div",{className:`inline-flex items-center gap-1.5 ${k} rounded-full border ${r.bg} ${r.border} ${n}`,children:[t.jsx(x,{size:u,className:`${r.color} ${r.animate?"animate-spin":""}`}),o&&t.jsx("span",{className:`font-medium ${r.color} ${p}`,children:r.label})]})}function q({status:e,className:a=""}){return t.jsx(w,{status:e,size:"sm",className:a})}function N({status:e,size:a=16,className:o=""}){const n=y(e),d=n.icon;return t.jsx(d,{size:a,role:"img","aria-label":n.label,className:`${n.color} ${n.animate?"animate-spin":""} ${o}`})}export{w as E,$ as L,N as S,q as a};
