const $=id=>document.getElementById(id);
const escapeText=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const finite=value=>typeof value==='number'&&Number.isFinite(value);
const number=(value,digits=0)=>finite(value)?value.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits}):'—';
const share=(value,digits=2)=>finite(value)?`${number(value*100,digits)}%`:'—';
const points=(value,digits=2)=>finite(value)?`${value>0?'+':''}${number(value*100,digits)}`:'—';
const dateText=value=>String(value??'').replace(/^(\d{4})(\d{2})(\d{2})$/,'$1-$2-$3');
const shortDate=value=>String(value??'').replace(/^\d{4}(\d{2})(\d{2})$/,'$1-$2');
const LIST={volatility:'基准一：近期波动率最高',recent_fall:'基准二：近期跌幅最大',own:'方法甲：只用本股信息',cross:'方法乙：加入同行信息',volatility_strong:'基准一＋尚未走弱筛选',recent_fall_strong:'基准二＋尚未走弱筛选',pool:'整个股票池',strong_pool:'尚未走弱的股票池'};
const SHORT={volatility:'基准一',recent_fall:'基准二',own:'方法甲',cross:'方法乙',volatility_strong:'基准一＋筛选',recent_fall_strong:'基准二＋筛选',pool:'整个股票池',strong_pool:'未走弱股票池'};
const SPEC={adaptive:'个股自适应门槛（主口径）',uniform:'统一门槛 10%（对照）',single:'单日跌幅超过 5%（补充）'};
const CLASS={early:'提前发现',late:'有急跌但不算提前',none:'没有急跌',undetermined:'无法判定',unsellable:'无法核实卖出'};
const DRIVER={market:'市场情绪',liquidity:'流动性',fundamentals:'基本面',stampede:'交易踩踏',policy:'政策监管',none:'没有任何标签'};
const state={spec:'adaptive',results:null,warnings:null};
function status(message,error=false){$('warn-status').textContent=message;$('warn-status').hidden=!message;$('warn-status').dataset.error=String(error);}
async function fetchJSON(path){const response=await fetch(new URL(`../${path}`,import.meta.url));if(!response.ok)throw Error(`HTTP ${response.status}`);return response.json();}
const table=(head,rows)=>`<thead><tr>${head.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody>`;
const num=text=>`<td class="num">${text}</td>`;

function renderResults(){
  const r=state.results,spec=r.specs[state.spec],names=r.list_names;
  const row=(key,entry,group)=>{const t=entry.total;return `<tr data-list="${key}" class="${group}"><td>${escapeText(LIST[key])}</td>${num(number(t.warnings))}${num(number(t.judged))}${num(number(t.early))}${num(number(t.late))}${num(number(t.none))}${num(number(t.undetermined))}${num(number(t.unsellable))}${num(`<strong>${share(t.early_rate)}</strong>`)}${num(share(t.early_all))}${num(share(t.fall_rate,1))}${num(share(t.rise_rate,1))}${num(group==='list'?`${number(entry.early_stocks)} / ${number(entry.early_declines)}`:'—')}${num(number(entry.not_weak))}</tr>`;};
  $('warn-results').innerHTML=table(['名单','预警','可判定且可卖出','提前发现','有急跌但不算提前','没有急跌','无法判定','无法核实卖出','提前发现率','按全部预警算','急跌率','大涨率','提前发现涉及的股票 / 下跌轮次','其中预警前尚未走弱'],
    [...names.map(n=>row(n,spec.lists[n],'list')),...['pool','strong_pool'].map(n=>row(n,spec.base[n],'base'))]);
  $('warn-results-note').textContent=`每份名单 ${r.warning_days.length} 天共 ${number(spec.lists.cross.total.warnings)} 条预警；股票池平均每天 ${number(r.pool.mean_size)} 只，其中尚未走弱的 ${number(r.pool.mean_not_weak)} 只。提前发现率的分母是可判定且可卖出的预警。`;
  const rate=n=>(spec.lists[n]||spec.base[n]).total.early_rate,L=spec.lists,B=spec.base;
  const word=(a,b)=>a>b?'高于':a<b?'低于':'等于';
  const lines=[
    `按课题说明的定义（不加筛选），基准一的提前发现率是 ${share(rate('volatility'))}，基准二是 ${share(rate('recent_fall'))}。基准二的 ${number(L.recent_fall.total.warnings)} 条预警里，预警前尚未走弱的有 ${number(L.recent_fall.not_weak)} 条${L.recent_fall.not_weak===0?'，所以按定义不可能算提前发现':''}；基准一有 ${number(L.volatility.not_weak)} 条。方法甲 ${share(rate('own'))}，方法乙 ${share(rate('cross'))}。`,
    `但是，从尚未走弱的股票里随机取 100 只，期望的提前发现率就有 ${share(rate('strong_pool'))}。方法甲${word(rate('own'),rate('strong_pool'))}这个水平，方法乙${word(rate('cross'),rate('strong_pool'))}这个水平。两份基准加上同样的筛选后是 ${share(rate('volatility_strong'))} 和 ${share(rate('recent_fall_strong'))}。${Math.max(rate('own'),rate('cross'))<=Math.max(rate('strong_pool'),rate('volatility_strong'),rate('recent_fall_strong'))?'同样筛选下的对照里至少有一个不低于两种候选方法，所以候选方法相对原始基准的差别不能归到所用的信号上，主要来自“尚未走弱”这道筛选。':'候选方法里有一种高于同样筛选下的全部对照；样本只有 8 个预警日，这个差别是否稳定无从判断。'}`,
    `加入同行信息的方法乙${word(rate('cross'),rate('own'))}只用本股信息的方法甲（${share(rate('cross'))} 对 ${share(rate('own'))}）。`,
    `急跌本身很常见：整个股票池里 ${share(B.pool.total.fall_rate,1)} 的预警在观察期内出现了急跌，但绝大多数在预警时已经走弱或起跌日离预警日不足 5 个交易日。`,
  ];
  $('warn-reading').innerHTML=lines.map(x=>`<p>${escapeText(x)}</p>`).join('');
  const days=r.warning_days,dayRow=(key,entry,label)=>`<tr data-list="${key}"><td>${escapeText(label)}</td>${entry.per_day.map(d=>num(number(d.early))).join('')}${num(`<strong>${number(entry.total.early)}</strong>`)}</tr>`;
  $('warn-days').innerHTML=table(['名单',...days.map(shortDate),'合计'],[...names.map(n=>dayRow(n,L[n],SHORT[n])),dayRow('strong_pool',B.strong_pool,'未走弱股票池（条数）'),
    `<tr data-list="strong_pool_rate"><td>未走弱股票池（比例）</td>${B.strong_pool.per_day.map(d=>num(share(d.judged?d.early/d.judged:null,1))).join('')}${num(share(B.strong_pool.total.early_rate,1))}</tr>`,
    `<tr data-list="market"><td>当日全样本中位数收益</td>${days.map(d=>num(share(r.market_median[d],1))).join('')}<td></td></tr>`]);
  const per=B.strong_pool.per_day,top=[...per].sort((a,b)=>b.early-a.early).slice(0,3),topShare=top.reduce((s,d)=>s+d.early,0)/Math.max(1,B.strong_pool.total.early);
  const falls=Object.entries(r.market_median).filter(([,v])=>v<=-0.04).map(([d,v])=>`${dateText(d)}（${share(v,1)}）`);
  const cross=Object.entries(B.pool.early_crossing_dates).sort((a,b)=>b[1]-a[1]).slice(0,2),crossShare=cross.reduce((s,[,v])=>s+v,0)/Math.max(1,B.pool.total.early);
  $('warn-days-note').textContent=`股票池里的提前发现有 ${share(topShare,0)} 来自 ${top.map(d=>dateText(d.date)).sort().join('、')} 这三个预警日；按首次越线日看，${share(crossShare,0)} 落在 ${cross.map(([d])=>dateText(d)).sort().join(' 和 ')} 两天。全样本中位数收益低于 −4% 的交易日有 ${falls.join('、')}。所以这些“提前发现”大体对应同一段行情。`;
  $('warn-diff-note').textContent=`涉及基准二的差是定义造成的：它的预警${L.recent_fall.not_weak===0?'全部':'绝大多数'}落在已经走弱的股票上，不可能算提前发现。基准一的 ${number(L.volatility.total.warnings)} 条预警里也只有 ${number(L.volatility.not_weak)} 条落在尚未走弱的股票上。与原始基准的差不能读成信号的作用，要看与同样筛选下的对照的差。`;
  $('warn-filing-note').textContent=`负面公告这一项只取 1 或 0.5，其余各项是 0 到 1 的百分位，所以它在等权排名里分量最重：方法甲的名单里 ${share(L.own.negative_filing/L.own.total.warnings,0)} 的预警带有这个标记，方法乙是 ${share(L.cross.negative_filing/L.cross.total.warnings,0)}，整个股票池是 ${share(B.pool.negative_filing/B.pool.total.warnings,0)}。`;
  $('warn-diff').innerHTML=table(['比较','前者','后者','差（百分点）','前者更高的天数','更低的天数','持平','按日重抽样的范围（百分点）'],
    (spec.differences||[]).map(d=>`<tr data-diff="${d.a}|${d.b}"><td>${escapeText(SHORT[d.a])} − ${escapeText(SHORT[d.b])}</td>${num(share(d.pooled_a))}${num(share(d.pooled_b))}${num(`<strong>${points(d.pooled_diff)}</strong>`)}${num(number(d.days_positive))}${num(number(d.days_negative))}${num(number(d.days_zero))}${num(d.resampling_spread?`${points(d.resampling_spread[0])} 至 ${points(d.resampling_spread[1])}`:'—')}</tr>`));
  const all=[...names.map(n=>[n,L[n]]),['pool',B.pool],['strong_pool',B.strong_pool]];
  $('warn-lead').innerHTML=table(['名单','至少 1 天','至少 3 天','至少 5 天','再要求预警日收益高于 −3%'],all.map(([n,e])=>`<tr data-list="${n}"><td>${escapeText(SHORT[n])}</td>${num(share(e.total.lead1_rate))}${num(share(e.total.lead3_rate))}${num(`<strong>${share(e.total.early_rate)}</strong>`)}${num(share(e.total.strict_rate))}</tr>`));
  $('warn-direction').innerHTML=table(['名单','急跌率','大涨率','两者之差（百分点）'],all.map(([n,e])=>`<tr data-list="${n}"><td>${escapeText(SHORT[n])}</td>${num(share(e.total.fall_rate,1))}${num(share(e.total.rise_rate,1))}${num(points(e.total.fall_rate-e.total.rise_rate,1))}</tr>`));
  const lead=L.cross.lead_days,total=Object.values(lead).reduce((a,b)=>a+b,0),early=Object.entries(lead).filter(([k])=>Number(k)>=5).reduce((s,[,v])=>s+v,0),before=Object.entries(lead).filter(([k])=>Number(k)<=0).reduce((s,[,v])=>s+v,0);
  $('warn-lead-note').textContent=`以方法乙为例：名单里观察期内出现急跌的 ${number(total)} 条预警中，起跌日不晚于预警日的有 ${number(before)} 条，比预警日晚 1 至 4 个交易日的有 ${number(total-before-early)} 条，晚 5 个交易日及以上的有 ${number(early)} 条（其中预警时尚未走弱的才算提前发现）。大涨率指观察期内出现同样幅度的上涨。`;
  renderEvents();renderSens();
}
function renderEvents(){
  const r=state.results,e=r.events[state.spec],names=r.list_names;
  if(!e){$('warn-events-summary').innerHTML='';$('warn-events').innerHTML='';$('warn-drivers').innerHTML='';return;}
  $('warn-events-summary').innerHTML=[`7 月共 ${number(e.events)} 轮下跌，涉及 ${number(e.stocks)} 只股票。其中有预警日比起跌日早至少 5 个交易日的 ${number(e.admissible)} 轮；再要求当天该股在股票池里、尚未走弱、可以卖出，剩 ${number(e.eligible)} 轮，这是漏报统计的分母。每天 100 个名额、8 天，任何名单最多发现 ${number(e.recall_upper_bound)} 轮。`,
    `有 ${number(e.left_censored)} 轮的首次越线日在 7 月最初几天，可能接着 6 月的下跌；${number(e.lookback_truncated)} 轮的起跌日回看期伸出了样本；${number(e.start_unknown)} 轮的起跌日无法判定。${state.spec==='adaptive'?`另有 ${number(e.early_warnings_outside_list)} 轮只在预警日锁定的门槛下成立，不在按窗口起点门槛列出的事件库里。`:''}`].map(x=>`<p>${escapeText(x)}</p>`).join('');
  $('warn-events').innerHTML=table(['名单','提前发现的轮次','其中该条预警本身也判为提前发现','漏报','占可提前发现事件的比例','随机名单的期望轮次'],names.map(n=>{const d=e.detection[n];return `<tr data-list="${n}"><td>${escapeText(LIST[n])}</td>${num(number(d.detected))}${num(number(d.detected_and_classed_early))}${num(number(d.missed))}${num(share(d.recall,1))}${num(number(d.expected_random,1))}</tr>`;}));
  const keys=[...r.drivers,'none'],dr=e.drivers,line=(label,s,key)=>`<tr data-drivers="${key}"><td>${escapeText(label)}</td>${num(number(s.n))}${keys.map(k=>num(share(s[k],1))).join('')}</tr>`;
  $('warn-drivers').innerHTML=table(['事件范围','轮次',...keys.map(k=>DRIVER[k])],[line('全部事件',dr.all,'all'),line('成交额最低的三分之一',dr.by_turnover_tercile['0'],'t0'),line('成交额居中的三分之一',dr.by_turnover_tercile['1'],'t1'),line('成交额最高的三分之一',dr.by_turnover_tercile['2'],'t2'),line('可提前发现的事件',dr.eligible,'eligible'),line('其中方法乙发现的',dr.by_list.cross.detected,'cross-detected'),line('其中方法乙漏掉的',dr.by_list.cross.missed,'cross-missed')]);
  $('warn-drivers-industry').innerHTML=table(['一级行业','轮次',...keys.map(k=>DRIVER[k])],Object.entries(dr.by_industry).filter(([,s])=>s.n>0).sort((a,b)=>b[1].n-a[1].n).map(([name,s])=>line(name,s,name)));
}
function renderSens(){
  const r=state.results,names=r.list_names,spec=r.specs[state.spec],rows=[];
  if(spec.sizes)for(const size of Object.keys(spec.sizes))rows.push(`<tr data-sens="K${size}"><td>每天 ${size} 只</td>${names.map(n=>num(`${share(spec.sizes[size][n].early_rate)}<small>${number(spec.sizes[size][n].early)} / ${number(spec.sizes[size][n].judged)}</small>`)).join('')}</tr>`);
  for(const [key,label] of [['uniform08','统一门槛 8%，每天 100 只'],['uniform','统一门槛 10%，每天 100 只'],['uniform12','统一门槛 12%，每天 100 只']])rows.push(`<tr data-sens="${key}"><td>${label}</td>${names.map(n=>{const t=r.specs[key].lists[n].total;return num(`${share(t.early_rate)}<small>${number(t.early)} / ${number(t.judged)}</small>`);}).join('')}</tr>`);
  $('warn-sens').innerHTML=table([`提前发现率（${SPEC[state.spec]}的前三行）`,...names.map(n=>SHORT[n])],rows);
}
function renderViewer(){
  const w=state.warnings,day=w.days.find(d=>String(d.date)===$('warn-day').value)||w.days[0],name=$('warn-list').value,rows=day.lists[name],classes=w.classes;
  const counts={};for(const row of rows)counts[classes[row[1]]]=(counts[classes[row[1]]]||0)+1;
  $('warn-viewer-note').textContent=`当天股票池 ${number(day.pool)} 只，尚未走弱 ${number(day.not_weak)} 只。主口径下：${classes.filter(c=>counts[c]).map(c=>`${CLASS[c]} ${counts[c]}`).join('，')}。`;
  $('warn-viewer').innerHTML=table(['名次','代码','简称','一级行业','自适应门槛','主口径结果','统一门槛结果','首次越线日','起跌日'],rows.map((row,i)=>`<tr data-code="${row[0]}" data-class="${classes[row[1]]}"><td class="num">${i+1}</td><td class="num">${row[0]}</td><td>${escapeText(w.names[row[0]]||'')}</td><td>${escapeText(w.industries[row[0]]||'')}</td>${num(share(row[5],1))}<td><span class="outcome ${classes[row[1]]}">${CLASS[classes[row[1]]]}</span></td><td><span class="outcome ${classes[row[2]]}">${CLASS[classes[row[2]]]}</span></td><td class="num">${row[3]?dateText(row[3]):'—'}</td><td class="num">${row[4]?dateText(row[4]):'—'}</td></tr>`));
}
function renderSamples(){
  const item=(label,value)=>`<div><dt>${label}</dt><dd>${value}</dd></div>`;
  $('warn-samples').innerHTML=state.results.samples.map(s=>{const k=s.known;return `<article class="sample ${s.class}" data-sample="${s.code}-${s.date}"><header><h3>${escapeText(s.name)} <span>${s.code}</span></h3><span class="outcome ${s.class}">${CLASS[s.class]}</span></header>
    <p class="sample-meta">预警日 ${dateText(s.date)}，名单第 ${s.rank} 位，${escapeText(s.industry.join(' / '))}</p>
    <h4>预警时已知</h4><dl>${item('近期日波动率',share(k.sigma,2))}${item('锁定的跌幅门槛',share(k.threshold,1))}${item('前 5 个交易日累计收益',share(k.recent_5d,1))}${item('价差相对此前的倍数',`${number(k.spread_ratio,2)}（池内百分位 ${share(k.spread_rank,0)}）`)}${item('3 日主力净流出占成交额',`${share(k.outflow_3d,1)}（百分位 ${share(k.outflow_rank,0)}）`)}${item('盘口失衡的变化',`${number(k.imbalance_change,3)}（百分位 ${share(k.imbalance_rank,0)}）`)}${item('同行价差倍数中位数',`${number(k.peer_spread,2)}（百分位 ${share(k.peer_spread_rank,0)}）`)}${item('同行净流出占比中位数',`${share(k.peer_outflow,1)}（百分位 ${share(k.peer_outflow_rank,0)}）`)}${item('近 5 日偏负面的重要公告',s.filings.length?s.filings.map(f=>`${escapeText(f.title)}（${escapeText(f.family)}，${escapeText(f.time.slice(0,16).replace('T',' '))}）`).join('；'):'无')}</dl>
    <h4>事后结果</h4><dl>${item('预警日当天收益',share(s.day_return,1))}${item('观察期内最大的 3 日跌幅',share(s.worst_3d_move,1))}${s.class==='early'?item('起跌日',`${dateText(s.start_of_decline)}（预警后第 ${s.lead} 个交易日）`)+item('首次越过门槛',dateText(s.first_crossing)):item('是否越过门槛','10 个交易日内没有')}</dl></article>`;}).join('');
}
async function initialize(){
  status('正在载入…');
  try{
    const [results,warnings]=await Promise.all([fetchJSON('data/warning/results.json'),fetchJSON('data/warning/warnings.json')]);
    if(results.schema!==1||warnings.schema!==1||results.lists_sha256!==warnings.lists_sha256)throw Error('数据文件不一致');
    state.results=results;state.warnings=warnings;
    $('warn-generated').textContent=String(results.generated_at||'').replace('T',' ').slice(0,16);
    $('warn-specs').innerHTML=Object.entries(SPEC).map(([key,label])=>`<button type="button" role="tab" data-spec="${key}" aria-selected="${key===state.spec}">${label}</button>`).join('');
    $('warn-specs').addEventListener('click',event=>{const button=event.target.closest('button[data-spec]');if(!button)return;state.spec=button.dataset.spec;for(const b of $('warn-specs').children)b.setAttribute('aria-selected',String(b===button));renderResults();});
    $('warn-day').innerHTML=warnings.days.map(d=>`<option value="${d.date}">${dateText(d.date)}</option>`).join('');
    $('warn-list').innerHTML=warnings.list_names.map(n=>`<option value="${n}"${n==='cross'?' selected':''}>${LIST[n]}</option>`).join('');
    $('warn-day').addEventListener('change',renderViewer);$('warn-list').addEventListener('change',renderViewer);
    renderResults();renderViewer();renderSamples();status('');window.warningPilot={state};
  }catch(error){status(`预警试点数据加载失败（${error.message}）。`,true);}
}
initialize();
