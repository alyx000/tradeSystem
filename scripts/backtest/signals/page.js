"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const {days,batches,rows,created,end} = JSON.parse($("data").textContent);
  const origins = {archive:"原档",supplement:"补充原档",recomputed:"规则复算",review:"独立复核",monitor:"观察与事件"};
  const original = b => b[4]==="archive" || b[4]==="supplement";
  const model = b => b[2]==="board-break-close" ? "board-break" : b[2];
  const batch = new Map(batches.map(b=>[b[0],b]));
  const dayList = Object.keys(days).sort().reverse();
  const fmt = n => n == null ? "—" : Number(n).toLocaleString("zh-CN");
  const time = s => s ? s.slice(11,19) : "—";
  const tag = (name,text,cls="") => {
    const node = document.createElement(name);
    node.textContent = text ?? "—";
    node.className = cls;
    return node;
  };
  function cell(line,text,sub,cls="") {
    const node = tag("td",text,cls);
    if (sub) node.append(tag("small",sub));
    line.append(node);
  }
  function options(el,items) {
    el.replaceChildren();
    for (const [value,text] of items) el.add(new Option(text,value));
  }
  options($("day"),[...dayList.map(d=>[d,d]),["","全部日期"]]);
  const models = new Map();
  for (const b of batches) {
    if (!models.has(b[2])) models.set(b[2],b[3]);
  }
  for (const [k,v] of Object.entries({"board-break":"断板反包 · 盘中","volume-record":"历史天量","course-0323":"0323 · 盘后","course-0811":"0811 · 梯量与二波","course-0823":"0823 · 平台首破","shape-pilot":"盘后形态复核"})) {
    if (models.has(k)) models.set(k,v);
  }
  const modelOptions=[...models.entries()].sort((a,b)=>a[1].localeCompare(b[1],"zh-CN"));
  options($("model"),[["","全部模型"],...modelOptions]);
  $("period").textContent=dayList.at(-1)+" 至 "+end+" · "+dayList.length+" 个开放日 · 仅本机";
  $("created").textContent="更新于 "+created.slice(0,19).replace("T"," ")+" 上海时间";
  let tab="list",index=0;
  const size=60;
  function card(label,value,note){
    const el=tag("div",label);
    el.append(tag("b",fmt(value)),tag("small",note));
    $("summary").append(el);
  }
  function returns(tr,r){
    for (const v of r[10]) {
      const ok=typeof v==="number";
      cell(tr,ok ? (v>0?"+":"")+(100*v).toFixed(2)+"%" : v,null,
        !ok?"muted":v>0?"up":v<0?"down":"");
    }
  }
  function expand(tr,texts) {
    tr.tabIndex=0;
    tr.setAttribute("aria-expanded","false");
    function flip() {
      const open=tr.getAttribute("aria-expanded")==="true";
      if(open) tr.nextElementSibling.remove();
      else {
        const sub=tag("tr",""),td=tag("td","","detail");
        td.colSpan=tr.cells.length;
        texts.forEach(s=>td.append(tag("div",s)));
        sub.append(td);
        tr.after(sub);
      }
      tr.setAttribute("aria-expanded",String(!open));
    }
    tr.onclick=flip;
    tr.onkeydown=e=>{ if(["Enter"," "].includes(e.key)){e.preventDefault();flip();} };
  }
  function details(r) {
    const b=batch.get(r[0]);
    const bits=["入选或跟踪依据　"+r[4],"原时点 "+time(b[9])+"　名单可用 "+time(r[3])+"　收盘基准 "+(r[18]??"缺数据")+"　规则 "+(b[10]||"待核")];
    if(r[7]!=null || r[13]!=null) bits.push((r[12]||"评分")+" "+(r[7]??"—")+"　量价名次 "+(r[13]??"—"));
    if(r[11] || r[14] || r[8]) bits.push("模型 "+(r[11]||"未标注")+"　判断 "+(r[8]||"未核实")+"　进入正式观察 "+(r[9]==null?"未核实":r[9]?"是":"否"));
    if(r[15]) bits.push(r[15]+" "+r[16]);
    if(r[19]) bits.push(r[19].map(e=>e.time+" "+e.label).join("　"));
    bits.push("环境 "+days[b[1]].map(v=>v||"待核").join(" / ")+"　行业来源 "+(r[20]||(r[5]?"当日原件":"缺档")));
    return bits;
  }
  function single(tr,r){
    const b=batch.get(r[0]);
    cell(tr,r[2],r[1]);cell(tr,b[1],time(b[9]||r[3]));
    cell(tr,b[3],origins[b[4]]+" · "+b[11]);
    cell(tr,r[5]);cell(tr,r[6] ? "第 "+r[6]+" 名" : "—",r[7]!=null ? (r[12]||"分数")+" "+r[7] : "");
    cell(tr,r[8] || (r[14]?"待核":"—"));
    returns(tr,r);
    expand(tr,details(r));
  }
  function multiple(tr,g){
    const r=g.items[0],b=batch.get(r[0]);
    cell(tr,r[2],r[1]);cell(tr,b[1]);cell(tr,g.models.size);
    const names=[...new Set(g.items.map(s=>batch.get(s[0])[3]))];
    cell(tr,names.join(" · "),g.items.some(s=>batch.get(s[0])[6]==="partial")?"含部分覆盖":"全部完整","wraptext");
    returns(tr,r);
    expand(tr,g.items.map(s=>batch.get(s[0])[3]+"　"+s[4]));
  }
  function coverage(tr,b){
    cell(tr,b[3],b[2]);cell(tr,b[1],time(b[9]));cell(tr,origins[b[4]]);
    cell(tr,b[11],null,b[6]==="complete"?"ok":b[6]==="skipped"?"muted":"warn");
    cell(tr,fmt(b[7]));cell(tr,b[8] || (b[6]==="complete"?"通过核验":"待核"),null,"wraptext");
    expand(tr,["时槽 "+b[5]+"　规则 "+(b[10]||"未确认")]);
  }
  function draw(){
    const day=$("day").value, source=$("source").value, key=$("model").value, q=$("stock").value.trim().toLowerCase();
    const strict=$("complete").checked;
    const dateOk=b=>!day||day===b[1];
    const include=b=>dateOk(b)&&(!strict||b[6]==="complete");
    const matches=b=>(!key||key===b[2])&&(!source||(source==="original"?original(b):source===b[4]));
    const textOk=r=>!q||[r[1],r[2],r[5]].some(x=>x&&x.toLowerCase().includes(q));
    const raw=batches.filter(b=>dateOk(b)&&original(b));
    // 选股统计跟随完整性筛选，批次覆盖仍展示所选日期的全部原档。
    const counted=raw.filter(b=>include(b)&&b[7]!=null);
    const total=counted.length?counted.reduce((n,b)=>n+b[7],0):null;
    const groups=new Map(),picked=[];
    for(const r of rows){
      const b=batch.get(r[0]);
      if(!include(b))continue;
      if(original(b)){
        const id=b[1]+"/"+r[1];
        if(!groups.has(id))groups.set(id,{models:new Set(),items:[]});
        const g=groups.get(id);g.models.add(model(b));g.items.push(r);
      }
      if(matches(b)&&textOk(r))picked.push(r);
    }
    const multi=[...groups.values()].filter(g=>g.models.size>1);
    $("summary").replaceChildren();
    const completeN=raw.filter(b=>b[6]==="complete").length;
    const partialN=raw.filter(b=>b[6]==="partial").length;
    const gap=raw.filter(b=>!["complete","partial","skipped"].includes(b[6])).length;
    card("原始选股 · 人次",total,(day||"全部日期")+(strict?" · 仅完整批次":" · 含部分覆盖"));
    card("同股多模型 · 股日",total===null?null:multi.length,strict?"仅完整批次":"按信号日和股票去重");
    card("可读批次",completeN+partialN,"完整 "+completeN+" · 部分 "+partialN);
    card("缺口批次",gap,"未归档、来源失败或待核");
    const isMulti=tab==="multi",isCoverage=tab==="coverage";
    $("source").disabled=isMulti;
    $("stock").disabled=isCoverage;
    for(const id of ["list","multi","coverage"])$(id).setAttribute("aria-pressed",String(id===tab));
    const data=isCoverage?batches.filter(b=>include(b)&&matches(b)):
      isMulti?multi.filter(g=>g.items.some(textOk)&&g.items.some(r=>!key||batch.get(r[0])[2]===key)).sort((a,b)=>b.models.size-a.models.size):
      picked;
    const labels=isCoverage?["模型","日期","来源","状态","已核人次","说明"]:
      [...(isMulti?["股票","日期","模型数","同日入选模型"]:["股票","信号日","模型","行业","原排名 / 分数","AI 判断"]),"T+1","T+3","T+5","T+10"];
    const head=tag("tr","");
    labels.forEach(h=>head.append(tag("th",h)));
    $("head").replaceChildren(head);
    const pages=Math.max(1,Math.ceil(data.length/size));
    index=Math.min(index,pages-1);
    const body=$("body");
    body.replaceChildren();
    for(const item of data.slice(index*size,(index+1)*size)){
      const tr=tag("tr","");
      (isCoverage?coverage:isMulti?multiple:single)(tr,item);
      body.append(tr);
    }
    body.parentElement.parentElement.scrollTop=0;
    const label=isMulti?" 个股日":isCoverage?" 个批次":" 条记录";
    $("result").textContent="当前筛选 "+fmt(data.length)+label+"　"+(data.length?"点行查看依据":"请查看批次和缺口，空白不代表零命中")+(day?"　"+days[day].map(v=>v||"待核").join(" / "):"");
    $("counter").textContent=(index+1)+" / "+pages;
    $("prev").disabled=index===0;
    $("next").disabled=index===pages-1;
  }
  function resetPage(){index=0;draw();}
  for(const id of ["day","stock","model","source","complete"]) $(id).oninput=resetPage;
  for(const id of ["list","multi","coverage"])$(id).onclick=()=>{tab=id;resetPage();};
  $("prev").onclick=()=>{index--;draw();};
  $("next").onclick=()=>{index++;draw();};
  $("reset").onclick=()=>{tab="list";$("day").value=end;$("source").value="original";$("model").value=$("stock").value="";$("complete").checked=false;resetPage();};
  draw();
})();
