// Optional history view. All paths and text are untrusted display data.
const decisionNames = {review:'复核候选',archive:'考虑归档',keep:'建议保留',inspect:'待判断'};
const comparisonNames = {growth:'增长',decrease:'减少',branches:'按上级看',top:'当前占用',uncertain:'不可比'};

function bytes(n, signed=false){
  if(!Number.isFinite(n)) return '未知';
  let v=Math.abs(n), unit=0;
  while(v>=1024 && unit<5){v/=1024;unit++;}
  const prefix=n<0?'−':(signed && n>0?'+':'');
  return prefix+Number(v.toFixed(v>=100?1:2))+' '+['B','KiB','MiB','GiB','TiB','PiB'][unit];
}

function localTime(stamp, short=false){
  const date=new Date(stamp);
  if(!Number.isFinite(date.getTime())) return '时间未知';
  const p=n=>String(n).padStart(2,'0');
  const day=p(date.getMonth()+1)+'/'+p(date.getDate());
  return short?day:date.getFullYear()+'/'+day+' '+p(date.getHours())+':'+p(date.getMinutes());
}

function shortPath(path, levels=3){
  const raw=String(path||'');
  const separator=!raw.startsWith('/')&&raw.includes('\\')?'\\':'/';
  const parts=raw.split(separator).filter(Boolean);
  return parts.length>levels?'…'+separator+parts.slice(-levels).join(separator):raw;
}

// Keep short names in the normal case. Disambiguate matching tails before
// filtering or pagination so the label remains stable as a user explores.
function pathLabels(rows,levels=3){
  const labels=new Map(), counts=new Map();
  for(const row of rows){
    if(labels.has(row.path)) continue;
    const label=shortPath(row.path,levels);
    labels.set(row.path,label);
    counts.set(label,(counts.get(label)||0)+1);
  }
  for(const [path,label] of labels){
    if(counts.get(label)>1) labels.set(path,path);
  }
  return labels;
}

function revealPath(path){
  return `<div class="path-line"><code>${esc(path)}</code>
    <button type="button" class="copy" data-label="复制路径" data-cmd="${b64(path)}">复制路径</button></div>`;
}

function metric(label, value, hint, tone=''){
  return `<div class="metric ${tone}"><div>${esc(label)}</div><strong>${esc(value)}</strong>
    <small>${esc(hint)}</small></div>`;
}

function diskReadings(data){
  const disks=data.system.disks||[], volumes=data.changes.volumes||[];
  return disks.map((disk,i)=>{
    const known=Number.isFinite(disk.used_bytes)&&disk.total_bytes>0;
    const pct=known?Math.min(100,Math.max(0,disk.used_bytes/disk.total_bytes*100)):null;
    const delta=volumes[i]?.free_delta_bytes;
    return `<div class="capacity-line"><b>${esc(disk.name)}</b>
      ${known?`<span class="capacity-track" title="已用 ${bytes(disk.used_bytes)}，总容量 ${bytes(disk.total_bytes)}"><span style="width:${pct}%"></span></span>
        <span>已用 ${Math.round(pct)}% · 可用 <b>${bytes(disk.free_bytes)}</b> / ${bytes(disk.total_bytes)}</span>`:
        `<span>容量未知　${esc(disk.capacity_error||'')}</span>`}
      ${data.changes.baseline&&known?`<span>可用空间较基准 <b>${bytes(delta,true)}</b></span>`:''}</div>`;
  }).join('');
}

function renderMetrics(data){
  const m=data.measurements,c=data.changes,e=data.reclaim||{},audit=data.cleanup||{};
  const receipts=audit.receipts||[], latest=data.session_action;
  const readings=latest?latest.volumes:receipts.flatMap(r=>r.volumes||[]);
  const net=c.net_bytes, partial=c.status==='partial';
  const baseNote=c.status==='first_scan'?'首次扫描':c.status==='unavailable'?'没有可比基准':'同范围对比';
  const measured=readings.length===1?bytes(readings[0].free_delta_bytes,true):
    readings.length>1?'逐批查看':'未测量';
  const estimate=Number.isFinite(e.estimated_bytes)?bytes(e.estimated_bytes):'待核实';
  const note=e.items?.length?(e.unknown_count?e.unknown_count+' 项无法估算':e.items.length+' 个指定目标的分配空间'):'没有指定估算目标';
  const hint=partial?'可比部分 '+bytes(c.known_delta_bytes,true):
    c.baseline?'增 '+bytes(c.growth_bytes)+' · 减 '+bytes(c.decrease_bytes):baseNote;
  return `<section class="measure-panel panel" aria-label="存储概览"><div class="measures">
    ${metric(m.complete?'已扫描文件':'已扫描文件（有遗漏）',bytes(m.unique_bytes),m.files.toLocaleString()+' 个文件条目 · 硬链接去重')}
    ${metric('目录净变化',partial?'部分可比':Number.isFinite(net)?bytes(net,true):'暂无对比',hint,net>0?'gain':'')}
    ${metric('预计可释放',latest?'请复扫':estimate,latest?'操作后需重新估算':note)}
    ${metric(latest?'最近一批可用空间变化':audit.source==='baseline'?'上次清理时可用空间变化':'操作时可用空间变化',measured,
      readings.length?'同期读写也会影响结果':'没有操作前后读数','measured')}
    </div>${diskReadings(data)}</section>`;
}

function updateLiveAction(result){
  if(!tracked||!result.results?.length) return;
  DATA.session_action={volumes:result.receipt?.volumes||[]};
  document.querySelector('.measure-panel').outerHTML=renderMetrics(DATA);
  document.querySelector('#estimate-heading').textContent='操作前估算';
  document.querySelector('#priorities h2').textContent='操作前建议';
}

function timelineCaption(point, c){
  const label=point.checkpoint?' · 清理后':'';
  const selected=point.snapshot_id===c.baseline?.snapshot_id?' · 对比基准':'';
  return localTime(point.generated_at)+label+selected+'　'+bytes(point.unique_bytes)+(point.complete?'':'（有遗漏）');
}

function renderTimeline(data){
  const points=data.timeline, c=data.changes;
  if(points.length<2) return `<section class="panel history-note">
    <h2>本次已留作基准</h2><p>下次再扫相同目录，就可以看出空间变化。清理后再记录一次，方便追踪重新出现的文件。</p></section>`;
  const max=Math.max(1,...points.map(p=>p.unique_bytes));
  const bars=points.map((p,i)=>{
    const mark=p.snapshot_id===c.baseline?.snapshot_id;
    const height=Math.max(2,p.unique_bytes/max*100);
    const label=timelineCaption(p,c);
    return `<button type="button" class="time-point ${mark?'baseline':''} ${!p.complete?'incomplete':''}"
       aria-pressed="${i===points.length-1}" aria-label="${esc(label)}" data-index="${i}"
       onclick="choosePoint(this)" title="${esc(label)}">
       <span class="time-track"><span style="height:${height}%"></span></span>
       <small>${points.length<=6||!i||i===points.length-1?localTime(p.generated_at,true):' '}</small></button>`;
  }).join('');
  return `<section class="panel history-note"><div class="tracker-title"><h2>占用走势</h2>
    <span>最近 ${points.length} 次扫描</span></div>
    <div class="time-chart" role="group" aria-label="按扫描顺序选择记录查看大小">${bars}</div>
    <div class="point-note" aria-live="polite">${esc(timelineCaption(points[points.length-1],c))}</div></section>`;
}

function choosePoint(button){
  const box=button.closest('.history-note');
  box.querySelectorAll('.time-point').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  box.querySelector('.point-note').textContent=timelineCaption(DATA.timeline[Number(button.dataset.index)],DATA.changes);
}

function switcher(options, selected, label){
  return `<div class="switcher" role="group" aria-label="${esc(label)}">${options.map(([key,title])=>
    `<button type="button" data-view="${esc(key)}" aria-pressed="${selected===key}" onclick="selectView(this)">${esc(title)}</button>`).join('')}</div>`;
}

function searchBox(label){
  return `<label class="find"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M16 16l5 5"/></svg>
    <input type="search" aria-label="${esc(label)}" placeholder="${esc(label)}" oninput="refreshList(this)"></label>`;
}

function selectView(button){
  const section=button.closest('.explorer');
  section.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  refreshList(button);
}

function refreshList(control, more=false){
  const section=control.closest('.explorer'), list=section.querySelector('.explorer-rows');
  const view=section.querySelector('[aria-pressed=true]').dataset.view;
  const query=section.querySelector('input').value;
  const limit=more?Number(list.dataset.visible)+10:5;
  list.dataset.visible=limit;
  list.innerHTML=section.id==='workspace'?aiRows(DATA.workspaces,view,query,limit):directoryRows(DATA,view,query,limit);
}

function matches(query){
  const terms=query.trim().toLowerCase().split(/\s+/);
  return row=>{
    const haystack=[row.path,row.driver,row.name,row.tool,row.evidence].join(' ').toLowerCase();
    return terms.every(part=>haystack.includes(part));
  };
}

function moreButton(count,limit){
  return count>limit?`<button type="button" class="show-more" onclick="refreshList(this,true)">再看 ${Math.min(10,count-limit)} 项 · 还有 ${count-limit} 项</button>`:'';
}

function directoryRows(data,view,query='',limit=5){
  const c=data.changes;
  const rows=(view==='top'?data.top5:c[view])||[];
  const filtered=rows.filter(matches(query));
  const notes={
    growth:'按本层文件的净增长排序，不重复计算子目录。',
    decrease:'原路径减少也可能是移动或改名，不能据此认定已释放空间。',
    branches:'按第一级目录汇总增长，包含子目录。展开可看主要来源。',
    top:'当前占用前五项，含子目录。根目录中的直接文件单独列出。',
    uncertain:'两次覆盖不一致或共享关系变化，这些目录不计算涨跌。'
  };
  const count=c[view+'_count']??rows.length;
  const legend=`<p class="list-hint">${notes[view]}${count>rows.length?' 共 '+count+' 项，仅展示前 '+rows.length+' 项。':''}</p>`;
  if(!filtered.length){
    const empty=view==='top'?'已读范围内没有可单独归属的文件大小。请核对读取遗漏和共享文件。':'这段时间没有可列出的变化。';
    return legend+`<p class="list-empty">${query.trim()?'未找到匹配项，请修改关键词。':empty}</p>`;
  }
  const value=r=>view==='top'?r.size_bytes:r.change_bytes;
  const labels=pathLabels(rows);
  const max=Math.max(1,...rows.map(r=>Math.abs(value(r)||0)));
  const body=filtered.slice(0,limit).map(r=>{
    const n=value(r);
    const main=labels.get(r.path);
    const badge=r.kind==='new'?'新出现':r.kind==='gone'?'原路径消失':r.direct?'本层文件':'';
    const detail=view==='top'?esc(r.note):view==='uncertain'?esc(r.reason):
      view==='branches'?`主要增长来自 ${esc(shortPath(r.driver,5))}，增加 ${bytes(r.driver_bytes)}。`:
      `基准 ${bytes(r.before_bytes)} · ${esc(r.before_files)} 个文件<span class="arrow">→</span>本次 ${bytes(r.size_bytes)} · ${esc(r.files)} 个文件${r.per_day_bytes!=null?'　日均 '+bytes(r.per_day_bytes,true):''}`;
    return `<details class="dir-row"><summary>
      <span class="dir-main"><span class="dir-title">${esc(main)}${badge?`<small>${badge}</small>`:''}</span>
      ${Number.isFinite(n)?`<span class="mini-bar"><i style="width:${Math.abs(n)/max*100}%"></i></span>`:''}</span>
      <strong class="amount ${n<0?'down':''}">${view==='uncertain'?'未知':bytes(n,view!=='top')}</strong>
      </summary><div class="row-explain">${detail}${revealPath(r.path)}
      ${view==='branches'&&r.driver&&r.driver!==r.path?revealPath(r.driver):''}</div></details>`;
  }).join('');
  return legend+body+moreButton(filtered.length,limit);
}

function renderDirectories(data){
  const c=data.changes;
  const views=c.baseline?['growth','decrease','branches','top','uncertain'].filter(k=>k==='top'||c[k]?.length):['top'];
  const options=views.map(k=>[k,comparisonNames[k]]);
  const current=views[0];
  return `<section class="panel explorer" id="directories"><div class="tracker-title"><h2>${c.baseline?'哪些目录变了':'主要占用'}</h2>${searchBox('搜索目录')}</div>
    ${switcher(options,current,'目录统计方式')}
    <div class="explorer-rows" aria-live="polite" data-visible="5">${directoryRows(data,current)}</div></section>`;
}

function artifactDetails(item){
  const names={images:'帧图或预览',logs:'日志',temp:'临时文件或字节码'};
  const rows=Object.entries(item.artifact_bytes||{}).filter(([key,n])=>names[key]&&Number.isFinite(n));
  if(!rows.length) return '';
  return `<dl class="artifact-breakdown" aria-label="已包含的过程文件大小">${rows.map(([key,n])=>
    `<div><dt>${esc(names[key])}</dt><dd>${bytes(n)}</dd></div>`).join('')}</dl>`;
}

function aiRows(space,view,query='',limit=5){
  const labels=pathLabels(space.items,4);
  const filtered=space.items.filter(r=>view==='all'||r.decision===view).filter(matches(query));
  if(!filtered.length) return '<p class="list-empty">没有匹配的工作区项目。</p>';
  return filtered.slice(0,limit).map(r=>{
    const label=decisionNames[r.decision]||'待判断';
    const since=r.change_bytes==null?'无可比值':r.change_bytes===0?'持平':bytes(r.change_bytes,true);
    return `<details class="ai-row"><summary>
      <span class="role-tag role-${esc(r.decision)}">${label}</span>
      <span class="ai-title"><b>${esc(r.tool)} · ${esc(r.name)}</b><small>${esc(labels.get(r.path))}</small></span>
      <span class="ai-measure"><strong class="amount">${bytes(r.size_bytes)}</strong><small>${since}</small></span>
      </summary><div class="row-explain">
        <p>${esc(r.evidence)}${r.shared_files?'共享目录项 '+bytes(r.shared_bytes)+' 未计入本行。':''}</p>
        ${artifactDetails(r)}<p class="ai-step">${esc(r.next_step)}</p>${revealPath(r.path)}
      </div></details>`;
  }).join('')+moreButton(filtered.length,limit);
}

function renderWorkspaces(space){
  if(!space?.items?.length){
    return `<section class="panel" id="workspace"><h2>AI 工作区</h2>
      <p class="list-hint">已读范围内没有识别出工作区。自定义项目目录可以在扫描时用 <code>--ai-root</code> 指定。</p></section>`;
  }
  const filters=[['all','全部 '+space.items.length]];
  Object.entries(decisionNames).forEach(([key,label])=>{
    const count=space.items.filter(r=>r.decision===key).length;
    if(count) filters.push([key,label+' '+count]);
  });
  return `<section class="panel explorer" id="workspace">
    <div class="tracker-title"><h2>AI 工作区 <small>已读 ${bytes(space.totals.size_bytes)}</small></h2>
      ${searchBox('搜索工具、项目或用途')}</div>
    <p class="list-hint">按路径、文件类型和修改时间判断用途。同一目录可能有多种用途，请按文件核对。${space.omitted?'另有 '+esc(space.omitted)+' 项未展开，已计入总量。':''}</p>
    ${switcher(filters,'all','按处置建议筛选')}
    <div class="explorer-rows" aria-live="polite" data-visible="5">${aiRows(space,'all')}</div>
    <p class="list-hint">只统计非共享文件的逻辑长度。下方小字是较基准的变化。展开后的过程文件大小已计入本行，30 天未修改仅作为复核线索。</p></section>`;
}

function renderEstimate(e){
  if(!e?.items?.length) return '<p class="list-hint">还没有指定要估算的路径。核实具体目标后，可让助手重新估算。文件大小本身不能证明可释放多少。</p>';
  const labels=pathLabels(e.items);
  return `<p class="list-hint">按目标文件的已分配空间估算。共享数据、保留快照和其他写入都会影响实际结果。</p>
    ${e.items.map(item=>`<details class="estimate-row"><summary><span>${esc(labels.get(item.path))}</span>
      <strong>${bytes(item.estimated_bytes)}</strong></summary>
      <div class="row-explain">${item.reason?esc(item.reason):'共 '+esc(item.files)+' 个文件，逻辑大小 '+bytes(item.size_bytes)+'。仅模拟彻底移除的情形。'}
      ${revealPath(item.path)}</div></details>`).join('')}
    ${e.unknown_count&&e.known_bytes!=null?`<p class="list-hint">已知部分合计 ${bytes(e.known_bytes)}，其余目标暂无法估算。</p>`:''}`;
}

function renderAudit(audit){
  const status={completed:'已完成',cancelled:'已取消',failed:'失败',not_attempted:'未执行',already_missing:'原已不存在',partial:'部分完成'};
  const state={absent:'本次原路径不存在',present:'本次仍有同名目标',outside:'不在扫描范围内',unknown:'本次无法核实'};
  const receipts=audit.receipts||[];
  const labels=pathLabels(receipts.flatMap(r=>r.results));
  const notes=(audit.warnings||[]).map(s=>`<p class="tracking-warning">${esc(s)}</p>`).join('');
  if(!receipts.length) return notes+`<p class="list-hint">${audit.checkpoint?'本次已标为清理后基准。':''}没有可核对的操作回执，无法确认实际释放量。两次扫描间可用空间的变化还包括其他读写。</p>`;
  return notes+receipts.map(r=>`<div class="receipt">
    <div class="audit-heading">${esc(localTime(r.finished_at))} · ${r.mode==='trash'?'移到'+TW:'直接删除'} · ${status[r.status]||'未知'}${r.previously_covered?' · 历史回执，未重设基准':''}</div>
    ${(r.volumes||[]).map(v=>`<div class="audit-measure"><span>${esc(v.name)} 可用 ${bytes(v.before_free_bytes)} → ${bytes(v.after_free_bytes)}</span><b>${bytes(v.free_delta_bytes,true)}</b></div>`).join('')}
    ${r.results.map(t=>{
      const returned=t.status==='completed'&&t.current==='present';
      const note=returned?'复扫时同名目标又出现了，可能已重建':state[t.current]||'本次无法核实';
      const prior=Number.isFinite(t.estimated_bytes)?'当时预计 '+bytes(t.estimated_bytes)+' · ':'';
      return `<details class="receipt-target"><summary>${esc(labels.get(t.path))}<small>${prior}${status[t.status]||'未知'} · ${note}</small></summary>${revealPath(t.path)}</details>`;
    }).join('')}</div>`).join('')+
    '<p class="list-hint">仅记录本批操作期间的卷可用空间变化。不能全归因于清理，移入'+TW+'后也可能仍占空间。</p>';
}

function priorityPanel(data){
  const summary=data.summary||{}, c=data.changes;
  let headline=summary.overview;
  if(c.growth?.length) headline=pathLabels(c.growth).get(c.growth[0].path)+' 增长最多，增加 '+bytes(c.growth[0].change_bytes)+'。';
  return `<section class="panel advice" id="priorities"><h2>${data.session_action?'操作前建议':'先看什么'}</h2>
    <p>${esc(headline)}</p>${sumList(summary.priority)}</section>`;
}

function renderSystemChanges(items){
  if(!items?.length) return '';
  return `<details class="details-note system-changes">
    <summary>系统项目的变化 · ${items.length} 项</summary>
    <p>只对比两次都在同一卷上读到的项目，部分内容可能也在目录排行里。不要重复相加或当作清理收益。</p>
    ${items.map(row=>`<div class="audit-measure"><span>${esc(row.name)} · ${esc(row.path)}</span>
      <b>${bytes(row.before_bytes)} → ${bytes(row.size_bytes)}（${bytes(row.change_bytes,true)}）</b></div>`).join('')}
    </details>`;
}

function renderTracking(data){
  const c=data.changes, m=data.measurements, audit=data.cleanup||{}, base=c.baseline;
  const mark=data.demo?'合成演示 · 卷容量为模拟读数':'';
  const actions=['green','yellow','red'].some(k=>data[k]?.length);
  const heading=base?(c.selector==='cleanup'?'清理后的空间变化':'存储变化报告'):'存储分析报告';
  const dates=base?localTime(base.generated_at)+' 至 '+localTime(data.generated_at):localTime(data.generated_at);
  const elapsed=c.elapsed_seconds>=86400?' · '+Number((c.elapsed_seconds/86400).toFixed(1))+' 天':'';
  document.title=heading+' · storage-analyzer';
  document.body.classList.add('tracked');
  document.querySelector('h1').textContent=heading;
  document.getElementById('meta').textContent=dates+elapsed+' · 扫描耗时 '+data.scan_seconds+' 秒';
  const jump=document.getElementById('suggest-link');
  jump.href=actions?'#action-items':'#priorities';
  jump.textContent=actions?'查看处理建议':'查看优先建议';
  document.getElementById('jump-nav').innerHTML=`<a href="#directories">目录分析</a><a href="#workspace">AI 工作区</a><a href="#review">清理复核</a><a href="#coverage">扫描范围</a>`;
  const warn=(c.warnings||[]).slice(0,4);
  if(!m.complete) warn.push('有未能读取或未能辨认的文件，已扫描大小只代表已知部分。');
  if(c.uncertain_count) warn.push('有 '+c.uncertain_count+' 个目录无法完整比较，已从增减排行排除。');
  return `${mark?`<div class="demo-flag">${mark}</div>`:''}
    ${warn.length?`<div class="tracking-warning">${warn.map(esc).join(' ')} <a href="#coverage">查看依据</a></div>`:''}
    ${renderMetrics(data)}
    ${renderSystemChanges(c.system)}
    <div class="track-grid">${renderDirectories(data)}
      <aside>${renderTimeline(data)}${priorityPanel(data)}</aside>
    </div>
    ${renderWorkspaces(data.workspaces)}
    <div class="review-grid" id="review">
      <section class="panel"><h2 id="estimate-heading">${data.session_action?'操作前估算':'预计可释放'}</h2>${renderEstimate(data.reclaim)}</section>
      <section class="panel"><h2>${audit.source==='baseline'?'上次清理复核':'清理复核'}</h2>${renderAudit(audit)}</section>
    </div>
    <section id="coverage">${renderCoverage(data.coverage,data.system)}
      <details class="details-note"><summary>计量方式与历史记录</summary>
        <p>每个硬链接文件在已扫描总量中只计算一次，共享文件共 ${bytes(m.shared_bytes)}，涉及 ${esc(m.shared_entries)} 个目录项。目录增减比较本层非共享文件，按路径归类，移动或改名可以同时造成一增一减。</p>
        <p>逻辑大小和磁盘分配空间可能不同。卷读数包含扫描范围外的变化。1 MiB 为 1,048,576 字节，1 GiB 为 1,024 MiB。</p>
        <p>本次记录　<code>${esc(data.snapshot_id)}</code>${base?`<br>对比基准　<code>${esc(base.snapshot_id)}</code>`:''}</p>
      </details>
    </section>`;
}
