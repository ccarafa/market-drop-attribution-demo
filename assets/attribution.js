import {PAGE_SIZE,isFiniteNumber as finite} from './study-core.js?v=20261015-1';

const $=id=>document.getElementById(id);
const escapeText=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const dateText=value=>String(value??'').replace(/^(\d{4})(\d{2})(\d{2})$/,'$1-$2-$3');
const number=(value,digits=2)=>finite(value)?value.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits}):'—';
const percent=(value,digits=2)=>finite(value)?`${value>0?'+':''}${number(value*100,digits)}%`:'—';
const share=value=>finite(value)?`${number(value*100,0)}%`:'—';
const magnitude=value=>finite(value)?`${number(Math.abs(value)*100,2)}%`:'—';
const whole=value=>finite(value)?Math.round(value).toLocaleString('zh-CN'):'—';
const ratio=value=>finite(value)?`${number(value,2)}×`:'—';
const compact=value=>!finite(value)?'—':Math.abs(value)>=1e8?`${number(value/1e8,2)} 亿`:Math.abs(value)>=1e4?`${number(value/1e4,2)} 万`:number(value,0);
const timeText=value=>value?String(value).slice(5,16).replace('T',' '):'—';
const dateTime=value=>value?String(value).replace('T',' ').replace('+08:00','（上海时间）'):'未提供';
const barTime=label=>{if(typeof label!=='string')return'—';const [session,bar]=label.split(':').map(Number);if(!Number.isInteger(session)||!Number.isInteger(bar))return'—';const minutes=(session===0?9*60+30:13*60)+bar*5;return `${String(Math.floor(minutes/60)).padStart(2,'0')}:${String(minutes%60).padStart(2,'0')}`;};
const fallbackFlags={invalid_return:'当日收益无效',invalid_price:'价格记录无效',reference_history_missing:'缺少上一观测日，参考价连续性未核查',reference_gap_gt_1pct:'参考前收与上一观测日末价相差超过 1%',extreme_return_gt_50pct:'当日收益绝对值超过 50%',volume_history_lt_5:'成交量此前 5 日有效观察不足',spread_history_lt_5:'价差此前 5 日有效观察不足',imbalance_history_lt_5:'盘口失衡此前 5 日有效观察不足',invalid_volume:'当日成交量无效',invalid_spread:'当日价差无效',invalid_imbalance:'当日盘口失衡无效'};
const TOLERANCE=1e-12;
let index=null,shard=null,events=[],filtered=[],selected=null,page=0,toastTimer=null,loadVersion=0;
const shardCache=new Map();
const controls=['attr-date','attr-direction','attr-threshold','attr-industry','attr-search','attr-sort','attr-reset'];

function status(message,error=false){$('attr-status').textContent=message;$('attr-status').hidden=!message;$('attr-status').dataset.error=String(error);$('attr-status').setAttribute('role',error?'alert':'status');$('attr-retry').hidden=!error;}
function notify(message){$('attr-toast').textContent=message;$('attr-toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('attr-toast').hidden=true,4500);}
async function fetchJSON(path){const response=await fetch(new URL(`../${path}`,import.meta.url));if(!response.ok)throw Error(`HTTP ${response.status}`);return response.json();}
const stockName=symbol=>index?.stocks?.[symbol]?.name||'';
const stockIndustry=symbol=>index?.stocks?.[symbol]?.industry||'';
// Fine-industry peer group: third-level industry, or the second level when the third has too few sample peers.
const stockFine=symbol=>{const s=index?.stocks?.[symbol];return s?.g==='L3'?s.l3:s?.g==='L2'?s.l2:'';};
const fineLevel=symbol=>index?.stocks?.[symbol]?.g==='L2'?'申万二级行业':'申万三级行业';
const splitShares=shares=>Array.isArray(shares)&&shares.length===4?shares:[0,0,0,1];
const featureLabel=feature=>feature==='flow'?'成交与盘口交易本身（未被公开信息覆盖的部分）':(index?.feature_labels?.[feature]||index?.flow_labels?.[feature]||feature);
const familyLabel=family=>index?.families?.[family]?.label||family;
const windowLabel=window=>index?.window_labels?.[window]||window;
const calibrationKey=event=>`${event.r<0?'down':'up'}:${event.t}`;
const topCause=event=>event.causes?.length?Math.max(...event.causes.map(c=>c.p||0)):0;

export function filterEvents(rows,{direction='down',threshold=0.05,industry='',search='',sort='magnitude'}={},names={}){
  const query=String(search).trim().toLowerCase(),limit=Number(threshold);
  const out=rows.filter(event=>finite(event.r)&&Math.abs(event.r)>limit+TOLERANCE&&(direction==='all'||(direction==='down'?event.r<0:event.r>0))&&(!industry||event.industry===industry)&&(!query||String(event.symbol).includes(query)||String(names[event.symbol]||'').toLowerCase().includes(query)));
  const bySymbol=(a,b)=>String(a.symbol).localeCompare(String(b.symbol));
  if(sort==='specific')out.sort((a,b)=>(b.shares?.at(-1)??0)-(a.shares?.at(-1)??0)||Math.abs(b.r)-Math.abs(a.r)||bySymbol(a,b));
  else if(sort==='top_cause')out.sort((a,b)=>topCause(b)-topCause(a)||Math.abs(b.r)-Math.abs(a.r)||bySymbol(a,b));
  else if(sort==='symbol')out.sort(bySymbol);
  else out.sort((a,b)=>Math.abs(b.r)-Math.abs(a.r)||bySymbol(a,b));
  return out;
}
function currentFilters(){return {direction:$('attr-direction').value,threshold:$('attr-threshold').value,industry:$('attr-industry').value,search:$('attr-search').value,sort:$('attr-sort').value};}

function renderList(){
  const pages=Math.ceil(filtered.length/PAGE_SIZE);page=Math.max(0,Math.min(page,Math.max(0,pages-1)));
  $('attr-event-count').textContent=`${number(filtered.length,0)} 个事件`;
  $('attr-page').textContent=pages?`${page+1} / ${number(pages,0)}`:'0 / 0';
  $('attr-prev').disabled=page===0||!pages;$('attr-next').disabled=page+1>=pages;
  const visible=filtered.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE);
  $('attr-event-list').innerHTML=visible.length?visible.map(event=>{
    const active=selected&&selected.id===event.id,up=event.r>0,shares=splitShares(event.shares);
    return `<button type="button" class="event-item" data-event-id="${escapeText(event.id)}" aria-pressed="${Boolean(active)}" aria-label="${escapeText(event.symbol)} ${escapeText(stockName(event.symbol))}，${dateText(event.date)}，${up?'上涨':'下跌'} ${magnitude(event.r)}"><strong>${escapeText(event.symbol)}</strong><span class="event-change ${up?'up':''}">${percent(event.r)}</span><span class="event-name">${escapeText(stockName(event.symbol)||'—')}${event.industry?` · ${escapeText(event.industry)}`:''}</span><span class="event-state ${event.screened?'':'flagged'}">${event.screened?'通过筛查':'口径待核查'}</span><span class="event-mini" aria-hidden="true"><i class="share-market" style="width:${shares[0]*100}%"></i><i class="share-industry" style="width:${shares[1]*100}%"></i><i class="share-fine" style="width:${shares[2]*100}%"></i><i class="share-specific" style="width:${shares[3]*100}%"></i></span></button>`;
  }).join(''):'<div class="ledger-empty"><strong>没有符合条件的事件</strong>可放宽阈值、切换方向或行业，或点击“重置”。</div>';
}

function renderEmpty(){
  $('attr-selection').innerHTML='<div><span class="section-label">所选事件</span><h2 id="attr-selection-heading">没有匹配事件</h2><p>调整左侧条件后继续查看归因。</p></div>';
  $('attr-quality').hidden=true;$('attr-share-bar').innerHTML='';$('attr-share-bar').setAttribute('aria-label','没有匹配事件');$('attr-decomp-table').innerHTML='';
  $('attr-causes').innerHTML='<li class="evidence-waiting">当前筛选结果为空。</li>';$('attr-evidence').innerHTML='<p class="evidence-waiting">当前筛选结果为空。</p>';
  $('attr-availability').textContent='未选择事件。';$('attr-export').disabled=true;
}

function causeNote(cause,event){
  const table=index.calibration?.[calibrationKey(event)],base=table?.base_rate,direction=event.r<0?'下跌':'上涨',threshold=`${number(event.t*100,0)}%`;
  if(cause.f==='flow'){
    const signals=cause.signals||[];
    const listed=signals.length?`<ul class="signal-list">${signals.map(s=>`<li>${escapeText(featureLabel(s.f))}${finite(s.lr)?`（似然比 ${number(s.lr,2)}）`:''}</li>`).join('')}</ul>`:'';
    return `${signals.length?'当日成交与盘口出现以下异常，属于交易本身的证据：':'未发现公开信息或明显的成交盘口异常；按本方法，剩余部分归于交易本身。'}${listed}`;
  }
  if(!finite(cause.lr))return '样本中没有足够观察用于校准。';
  const basis=(index.basis_labels?.[String(cause.wd)]||'')+(cause.g?`与同属“${escapeText(index.family_labels?.[cause.g]||cause.g)}”的其他证据合并计权，只计一次。`:'');
  return `样本中出现该证据的股票日，${share(cause.er)} 当日${direction}超过 ${threshold}${finite(base)?`（全样本约 ${share(base)}）`:''}；似然比 ${number(cause.lr,2)}，${number(cause.n,0)} 个异动日出现过该证据。${basis}`;
}

function renderSelection(){
  const e=selected,up=e.r>0,name=stockName(e.symbol);
  const fineName=stockFine(e.symbol);
  $('attr-selection').innerHTML=`<div><span class="section-label">所选日事件</span><h2 id="attr-selection-heading">${escapeText(e.symbol)}<small>${escapeText(name||'名称未知')}${e.industry?` · ${escapeText(e.industry)}`:''}${fineName?` / ${escapeText(fineName)}`:''} · ${dateText(e.date)}</small></h2><p><span class="screen-badge ${e.screened?'':'flagged'}">${e.screened?'通过口径筛查':'口径待核查'}</span> 当日末价 ${number(e.price)}，参考前收 ${number(e.prev_close)}</p></div><div class="selected-quote"><span>当日${up?'涨幅':'跌幅'}</span><strong class="${up?'up':''}">${percent(e.r)}</strong><small>当日末价 / 参考前收 − 1</small></div>`;
  const flags=Array.isArray(e.flags)?e.flags:[];
  $('attr-quality').hidden=!flags.length&&e.screened;
  if(!$('attr-quality').hidden){$('attr-quality').className=`quality-note ${e.screened?'':'flagged'}`;$('attr-quality').innerHTML=`<strong>${e.screened?'口径提示':'该事件未进入筛查后基准'}</strong><ul>${flags.map(flag=>`<li>${escapeText(fallbackFlags[flag]||flag)}</li>`).join('')}</ul>`;}
}

function renderDecomposition(){
  const e=selected,[market,industry,fine,specific]=splitShares(e.shares),up=e.r>0,word=up?'上涨':'下跌';
  $('attr-share-bar').innerHTML=[['share-market',market,'市场'],['share-industry',industry,'行业'],['share-fine',fine,'细分同行'],['share-specific',specific,'个股特有']].map(([cls,value,label])=>`<span class="${cls}" style="width:${Math.max(0,value*100)}%" title="${label} ${share(value)}">${value>=.12?`${label} ${share(value)}`:''}</span>`).join('');
  $('attr-share-bar').setAttribute('aria-label',`收益分解：市场共同因素 ${share(market)}，行业共同因素 ${share(industry)}，细分同行共同因素 ${share(fine)}，个股特有 ${share(specific)}`);
  const industryText=finite(e.i)?`${percent(e.i)}<small>${escapeText(e.industry||'行业')}同日中位数，${number(e.peers,0)} 只同行（剔除本股）</small>`:`不适用<small>${e.industry?'行业样本不足 8 只':'无行业标签'}</small>`;
  const fineName=stockFine(e.symbol);
  const fineText=finite(e.f)?`${percent(e.f)}<small>${escapeText(fineName||'细分行业')}（${fineLevel(e.symbol)}）同日中位数，${number(e.fp,0)} 只同行（剔除本股）；只计市场与行业尚未覆盖的同向部分</small>`:`不适用<small>${fineName?'当日有效同行不足 5 只':'样本内细分同行不足 5 只'}</small>`;
  $('attr-decomp-table').innerHTML=`<div class="market"><dt>市场共同因素 ${share(market)}</dt><dd>${percent(e.m)}<small>同日筛查后样本收益中位数（剔除本股）；样本跌逾 5% 占比 ${share(e.breadth)}</small></dd></div><div class="industry"><dt>行业共同因素 ${share(industry)}</dt><dd>${industryText}</dd></div><div class="fine"><dt>细分同行共同因素 ${share(fine)}</dt><dd>${fineText}</dd></div><div class="specific"><dt>个股特有部分 ${share(specific)}</dt><dd>${percent(e.r*specific)}<small>个股收益中未被同向市场、行业与细分同行部分覆盖的幅度；以下原因只分配这一部分</small></dd></div>`;
  $('attr-decomp-caption').textContent=`${stockName(e.symbol)||e.symbol} ${dateText(e.date)} ${word} ${magnitude(e.r)}：市场 ${share(market)}、行业 ${share(industry)}、细分同行 ${share(fine)}、个股特有 ${share(specific)}`;
}

function renderCauses(){
  const e=selected,causes=e.causes||[];
  $('attr-causes').innerHTML=causes.length?causes.map(cause=>`<li class="cause-item ${cause.f==='flow'?'flow':''}"><span class="cause-rank" aria-hidden="true"></span><div><div class="cause-label">${escapeText(featureLabel(cause.f))}</div><div class="cause-note">${causeNote(cause,e)}</div></div><div class="cause-prob"><strong>${share(cause.p)}</strong><div class="cause-track"><i style="width:${Math.max(0,(cause.p||0)*100)}%"></i></div></div></li>`).join(''):'<li class="evidence-waiting">没有可分配的原因。</li>';
}

const resolveNews=refs=>(refs||[]).map(ref=>({...(shard?.news?.[String(ref.id)]||{title:'（文章记录缺失）'}),...ref}));
const COLLAPSED=3;
function itemRows(items,kind){
  if(!items?.length)return '<p class="empty-note">该窗口内没有记录。</p>';
  const rows=items.map((item,index)=>{
    const link=item.url?`<a href="${escapeText(item.url)}" target="_blank" rel="noopener noreferrer">${escapeText(item.title)}</a>`:escapeText(item.title);
    const tags=[`<span class="tag window-${escapeText(item.window)}">${escapeText(windowLabel(item.window))}</span>`];
    if(kind==='anno')tags.push(`<span class="tag">${escapeText(familyLabel(item.family))}</span>`,finite(item.direction)&&item.direction!==0?`<span class="tag ${item.direction<0?'dir-neg':'dir-pos'}">${item.direction<0?'偏负面':'偏正面'}</span>`:'');
    if(kind==='news')tags.push(item.source?`<span class="tag">${escapeText(item.source)}</span>`:'',item.regulator?'<span class="tag">监管或政策</span>':'');
    return `<li${index>=COLLAPSED?' data-extra hidden':''}><span class="item-time">${timeText(item.time)}</span><span class="item-title">${link}</span><span class="item-tags">${tags.join('')}</span></li>`;
  }).join('');
  const toggle=items.length>COLLAPSED?`<button type="button" class="evidence-toggle text-button" data-total="${items.length}" aria-expanded="false">展开全部 ${items.length} 条</button>`:'';
  return `<ul class="item-list">${rows}</ul>${toggle}`;
}
function toggleEvidence(button){
  const expanded=button.getAttribute('aria-expanded')!=='true';
  button.previousElementSibling.querySelectorAll('li[data-extra]').forEach(li=>{li.hidden=!expanded;});
  button.setAttribute('aria-expanded',String(expanded));button.textContent=expanded?`收起，只显示前 ${COLLAPSED} 条`:`展开全部 ${button.dataset.total} 条`;
}
$('attr-evidence').addEventListener('click',event=>{const button=event.target.closest('.evidence-toggle');if(button)toggleEvidence(button);});

// One row per peer or linked company that moved beyond 5% the same day: its return, then why it moved.
function moverRows(codes,links={},notes={}){
  if(!codes?.length)return '<p class="empty-note">没有符合条件的公司。</p>';
  const line=(time,body)=>`<span class="mover-line"><span class="item-time">${timeText(time)}</span><span>${body}</span></span>`;
  const anchor=item=>item.url?`<a href="${escapeText(item.url)}" target="_blank" rel="noopener noreferrer">${escapeText(item.title)}</a>`:escapeText(item.title);
  const rows=codes.map((code,index)=>{
    const mover=shard?.movers?.[code]||{},name=stockName(code),fine=stockFine(code);
    const link=links[code]?resolveNews([{id:links[code]}]).map(item=>line(item.time,`<span class="tag">关联依据</span> ${anchor(item)}${item.source?` <span class="tag">${escapeText(item.source)}</span>`:''}`)).join(''):'';
    const annos=(mover.a||[]).map(item=>line(item.time,`${escapeText(item.title)} <span class="tag">${escapeText(familyLabel(item.family))}</span>`)).join('');
    const news=resolveNews((mover.n||[]).map(id=>({id}))).map(item=>line(item.time,`${anchor(item)}${item.source?` <span class="tag">${escapeText(item.source)}</span>`:''}`)).join('');
    const none=annos||news?'':'<span class="mover-line muted">该公司自身没有同向公告或报道记录。</span>';
    return `<li${index>=COLLAPSED?' data-extra hidden':''} data-mover="${escapeText(code)}"><span class="item-time mover-change ${mover.r>0?'up':'down'}">${percent(mover.r)}</span><span class="item-title"><strong>${escapeText(code)}</strong> ${escapeText(name||'名称未知')}${fine?`<small> · ${escapeText(fine)}</small>`:''}${notes[code]?` <span class="tag">${escapeText(notes[code])}</span>`:''}</span><span class="item-tags mover-evidence">${link}${annos}${news}${none}</span></li>`;
  }).join('');
  const toggle=codes.length>COLLAPSED?`<button type="button" class="evidence-toggle text-button" data-total="${codes.length}" aria-expanded="false">展开全部 ${codes.length} 条</button>`:'';
  return `<ul class="item-list mover-list">${rows}</ul>${toggle}`;
}
const ROLE={customer:'客户',supplier:'供应商',both:'客户兼供应商'};
function chainSection(e){
  const chain=e.ev?.chain;
  if(!chain)return '<p class="empty-note" id="attr-chain">本股没有披露过的上市客户或供应商记录，所在行业也没有达到门槛的行业往来。</p>';
  const word=e.r<0?'跌':'涨',pair=v=>Array.isArray(v)?v:[0,0];
  const [customers,suppliers]=pair(chain.n),[sameC,sameS]=pair(chain.same),[prevC,prevS]=pair(chain.prev),[filC,filS]=pair(chain.fil);
  const notes=Object.fromEntries((chain.mv||[]).map(([code,role,year])=>[code,`${ROLE[role]||role} · ${year} 年披露`]));
  const head=customers+suppliers?`披露过的上市客户 ${number(customers,0)} 家、供应商 ${number(suppliers,0)} 家。当日同向${word}超 5%：客户 ${number(sameC,0)} 家、供应商 ${number(sameS,0)} 家；反向 ${number(chain.opp,0)} 家。前一交易日同向${word}超 5%：客户 ${number(prevC,0)} 家、供应商 ${number(prevS,0)} 家。开盘前发布同向重要公告：客户 ${number(filC,0)} 家、供应商 ${number(filS,0)} 家。`:'本股没有披露过的上市客户或供应商记录。';
  const withheld=index.metadata?.supply_chain?.names_published===false&&(sameC+sameS+filC+filS)>0?'<p class="empty-note" data-chain-withheld>这些上下游公司的名单没有公开：关系数据的使用授权限于学术研究，不含转载。</p>':'';
  const movers=(chain.mv||[]).length?`<p class="empty-note">当日同向大幅波动的上下游公司（至多列 6 家）：</p>${moverRows(chain.mv.map(item=>item[0]),{},notes)}`:withheld;
  const filers=(chain.fl||[]).length?`<p class="empty-note">开盘前发布同向重要公告的上下游公司：</p><ul class="item-list">${chain.fl.map(([code,role,year,title,time,family])=>`<li><span class="item-time">${timeText(time)}</span><span class="item-title"><strong>${escapeText(code)}</strong> ${escapeText(stockName(code)||'')}：${escapeText(title)}</span><span class="item-tags"><span class="tag">${escapeText(ROLE[role]||role)} · ${escapeText(year)} 年披露</span><span class="tag">${escapeText(familyLabel(family))}</span></span></li>`).join('')}</ul>`:'';
  const industries=(chain.ind||[]).length?`<p class="empty-note">有供应链往来、当日集中${word}的行业（共 ${number(chain.li,0)} 个有往来的二级行业）：</p><ul class="limitation-list">${chain.ind.map(([name,stocks,moved,links])=>`<li>${escapeText(name)}：${number(stocks,0)} 只股票中 ${number(moved,0)} 只${word}超 5%；两行业之间披露的公司关系 ${number(links,0)} 对</li>`).join('')}</ul>`:(chain.li?`<p class="empty-note">有供应链往来的二级行业 ${number(chain.li,0)} 个，当日没有集中${word}的。</p>`:'');
  return `<div id="attr-chain"><p class="empty-note"><strong>上下游（披露的客户与供应商）</strong>　${head}</p>${movers}${filers}${industries}<p class="empty-note">客户与供应商关系取自公司披露，数据来源于中国研究数据服务平台（CNRDS）；多数披露于 2018 至 2020 年，可能已经变化。</p></div>`;
}
function preOpenBlock(e){
  const table=index.calibration?.[calibrationKey(e)],word=e.r<0?'下跌':'上涨',items=e.pre||[];
  if(!items.length)return '<div class="evidence-block" id="attr-pre"><h4>开盘前已出现的信号<small>只用前一交易日与开盘前的信息</small></h4><p class="empty-note">没有。</p></div>';
  const rows=items.map(f=>{const c=table?.features?.[f]||{},halves=(c.halves||[]).map(v=>finite(v)?number(v,2):'—').join(' / ');
    const verdict=c.reason==='benchmark'?'基准':c.admitted?'计入':(index.reason_labels?.[c.reason]||'未计入');
    return `<li data-pre="${escapeText(f)}">${escapeText(featureLabel(f))}<br><small>出现该信号的股票日中 ${share(c.event_rate_given_feature)} 当日${word}超过 ${number(e.t*100,0)}%（同期全样本 ${share(table?.base_rate_lead)}）；计权比值 ${finite(c.credit_ratio)?number(c.credit_ratio,2):'无法识别'}${c.interval?`，区间 ${number(c.interval[0],2)} 至 ${number(c.interval[1],2)}`:''}${halves?`；前半段 / 后半段 ${halves}`:''}。${escapeText(verdict)}。</small></li>`;}).join('');
  return `<div class="evidence-block" id="attr-pre"><h4>开盘前已出现的信号<small>只用前一交易日与开盘前的信息；样本内关联，不是预测检验</small></h4><ul class="limitation-list">${rows}</ul></div>`;
}
function relationBlock(e){
  const ev=e.ev||{},fineName=stockFine(e.symbol),[peerCount,same,withEvidence,opposite]=Array.isArray(e.pg)?e.pg:[0,0,0,0],word=e.r<0?'跌':'涨';
  const related=ev.related||[],links=Object.fromEntries(related);
  const head=fineName?`${escapeText(fineName)}（${fineLevel(e.symbol)}）· ${number(peerCount,0)} 只同行，${number(same,0)} 只同向${word}超 5%，其中 ${number(withEvidence,0)} 只有自身消息`:'样本内细分同行不足 5 只，没有同行组';
  const peers=fineName?`<p class="empty-note">同向大幅波动的同行（有自身消息者在前，最多列 6 只）：</p>${moverRows(ev.peers)}`:'';
  const linked=related.length?`<p class="empty-note">关联公司（此前被财经文章共同提及，不属同一细分行业）：</p>${moverRows(related.map(pair=>pair[0]),links)}`:'';
  const contrary=(ev.peers_opp||[]).length?`<p class="empty-note">方向相反且有自身消息的同行（共 ${number(opposite,0)} 只反向超 5%，不计入原因）：</p>${moverRows(ev.peers_opp)}`:'';
  return `<div class="evidence-block" id="attr-relations"><h4>同行、关联公司与上下游<small>${head}</small></h4>${peers}${linked}${contrary}${chainSection(e)}<p class="empty-note">涨跌幅为当日收盘口径，说明联动，不指明由谁带动。</p></div>`;
}

function renderEvidence(){
  const e=selected,ev=e.ev||{},flow=e.flow||{};
  const macro=shard?.macro_news||[];
  const flowRows=[['成交量 / 前 5 日中位数',ratio(e.vr)],['平均价差 / 前 5 日中位数',ratio(e.sr)],['盘口绝对失衡变化',finite(e.ic)?`${e.ic>0?'+':''}${number(e.ic*100,2)} 百分点`:'历史不足']];
  const mf=e.mf||{},mfShare=value=>finite(value)&&finite(mf.turnoverValue)&&mf.turnoverValue>0?`${compact(value)} 元（占成交额 ${(value/mf.turnoverValue*100).toFixed(1)}%）`:compact(value)+(finite(value)?' 元':'');
  if(e.mf){flowRows.push(['主力（大单+超大单）净流入',mfShare(mf.mainFlow)],['超大单净流入',mfShare(mf.netFlowXL)],['大单净流入',mfShare(mf.netFlowL)],['中小单净流入',mfShare(mf.smainFlow)],['全部净流入',mfShare(mf.netFlow)],['当日成交额',finite(mf.turnoverValue)?`${compact(mf.turnoverValue)} 元`:'—'],['成交笔数',whole(mf.dealAmount)]);}
  if(Object.keys(flow).length){flowRows.push(['开盘跳空',percent(flow.gap_return)],['最大 5 分钟跌幅',`${percent(flow.min_bar_return)}（${barTime(flow.min_bar_at)}）`],['最大 5 分钟涨幅',`${percent(flow.max_bar_return)}（${barTime(flow.max_bar_at)}）`],['日内最大回撤',`${percent(flow.max_drawdown)}（${barTime(flow.max_drawdown_at)}）`],['主动买入减卖出占比',finite(flow.net_buy_share)?`${flow.net_buy_share>0?'+':''}${number(flow.net_buy_share*100,1)} 百分点`:'—'],['大额成交占成交额',share(flow.big_print_share)],['笔均成交额',compact(flow.avg_trade_value)],['触及跌停快照数',number(flow.at_low_limit_snaps,0)],['跌停封单最大量',compact(flow.low_limit_queue_max)],['触及涨停快照数',number(flow.at_high_limit_snaps,0)]);}
  const contrary=(e.contrary||[]).map(f=>`<li>${escapeText(featureLabel(f))}</li>`).join('');
  const table=index.calibration?.[calibrationKey(e)],why=f=>{const r=table?.features?.[f]?.reason;return r&&r!=='below_threshold'?`（${escapeText(index.reason_labels?.[r]||r)}）`:'';};
  const weak=(e.weak||[]).map(f=>`<li>${escapeText(featureLabel(f))}${why(f)}</li>`).join('');
  const explain=(e.explain||[]).map(f=>`<li>${escapeText(featureLabel(f))}</li>`).join('');
  $('attr-evidence').innerHTML=`<div class="evidence-block"><h4>本公司公告<small>${number((ev.announcements||[]).length,0)} 条，按窗口标注</small></h4>${itemRows(ev.announcements,'anno')}</div>
  <div class="evidence-block"><h4>直接提及本股的财经文章<small>公众号来源，仅标题与链接</small></h4>${itemRows(resolveNews(ev.news_company),'news')}</div>
  <div class="evidence-block"><h4>本行业报道<small>${escapeText(e.industry||'无行业标签')}</small></h4>${itemRows(resolveNews(ev.news_industry),'news')}</div>
  <div class="evidence-block" id="attr-fine-news"><h4>细分行业报道<small>标题含“${escapeText(index?.stocks?.[e.symbol]?.l3||'细分行业')}”去掉级别标记后的名称</small></h4>${itemRows(resolveNews(ev.news_fine),'news')}</div>
  ${preOpenBlock(e)}
  ${relationBlock(e)}
  <div class="evidence-block"><h4>当日宏观、政策与市场背景<small>同日全市场共享</small></h4>${itemRows(macro.map(item=>({...item,window:'pre_open'})),'news')}</div>
  <div class="evidence-block"><h4>成交、资金流向与盘口<small>日汇总、供应商资金流向拆分与快照代理指标</small></h4><dl class="flow-grid">${flowRows.map(([k,v])=>`<dt>${escapeText(k)}</dt><dd>${v}</dd>`).join('')}</dl>${e.mf?'<p class="empty-note">资金流向按单笔成交金额分为小单、中单、大单、超大单；主力 = 大单 + 超大单。它描述成交单的大小，不识别交易者身份。</p>':''}</div>
  <div class="evidence-block"><h4>未计入原因的证据<small>反向、关联较弱或事后披露</small></h4>${contrary?`<p class="empty-note">与本次方向相反的信息：</p><ul class="limitation-list">${contrary}</ul>`:''}${weak?`<p class="empty-note">出现但未计入（计权比值低于 ${number(index.metadata?.min_lr??1.5,1)}，或未通过括号内的检验）：</p><ul class="limitation-list">${weak}</ul>`:''}${explain?`<p class="empty-note">当日收盘后的事后披露：</p><ul class="limitation-list">${explain}</ul>`:''}${!contrary&&!weak&&!explain?'<p class="empty-note">没有反向、弱关联或事后披露记录。</p>':''}</div>`;
  $('attr-availability').textContent=`日度证据可用时间：${dateTime(shard?.available_at)}。事件标识 ${e.id}。公告与文章时间为来源发布时间（上海时间）。`;
}

function exportEvent(){
  if(!selected)return;
  const moved=[...(selected.ev?.peers||[]),...(selected.ev?.peers_opp||[]),...(selected.ev?.related||[]).map(pair=>pair[0]),...(selected.ev?.chain?.mv||[]).map(item=>item[0])];
  const movers=Object.fromEntries([...new Set(moved)].map(code=>{const m=shard?.movers?.[code]||{};return [code,{name:stockName(code),fine_industry:stockFine(code),return:m.r??null,announcements:m.a||[],articles:resolveNews((m.n||[]).map(id=>({id})))}];}));
  const payload={schema_version:3,kind:'daily_event_attribution',in_sample_association:true,simulated:false,event:selected,news_items:{company:resolveNews(selected.ev?.news_company),industry:resolveNews(selected.ev?.news_industry),fine_industry:resolveNews(selected.ev?.news_fine)},supply_chain:{...(selected.ev?.chain||{}),source:index.metadata?.supply_chain?.citation||null},pre_open_signals:selected.pre||[],relations:{fine_industry:stockFine(selected.symbol),level:stockFine(selected.symbol)?fineLevel(selected.symbol):null,movers,links:resolveNews((selected.ev?.related||[]).map(pair=>({id:pair[1],linked_company:pair[0]})))},macro_news:shard?.macro_news||[],labels:{features:Object.fromEntries((selected.causes||[]).map(c=>[c.f,featureLabel(c.f)])),families:index.families,windows:index.window_labels},calibration:index.calibration?.[calibrationKey(selected)],metadata:{version:index.metadata?.version,builder_sha256:index.metadata?.builder_sha256,limitations:index.metadata?.limitations}};
  const blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=`attribution_${selected.id}.json`;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);notify('已导出本事件的归因记录。');
}

function selectEvent(id){
  const event=events.find(row=>row.id===String(id));if(!event)return;
  selected=event;renderList();renderSelection();renderDecomposition();renderCauses();renderEvidence();$('attr-export').disabled=false;
}

function applyFilters(){
  if(!shard)return;page=0;filtered=filterEvents(events,currentFilters(),Object.fromEntries(Object.entries(index.stocks||{}).map(([k,v])=>[k,v.name])));
  const t=Number($('attr-threshold').value),d=$('attr-direction').value;
  $('attr-rule-chip').textContent=`${d==='all'?'涨跌':d==='down'?'下跌':'上涨'}严格超过 ${number(t*100,0)}%`;
  if(!filtered.length){selected=null;renderList();renderEmpty();return;}
  selectEvent(filtered[0].id);
}

const LEVEL_FILES={'0.05':['0.05'],'0.03':['0.03','0.05'],'0.02':['0.02','0.03','0.05']};
async function loadDate(date){
  const version=++loadVersion;status(`正在载入 ${dateText(date)} 的事件…`);
  try{
    const manifest=index.shards?.[String(date)]?.levels||{};
    const files=(LEVEL_FILES[$('attr-threshold').value]||LEVEL_FILES['0.05']).map(level=>manifest[level]?.file||`data/attribution/events/${date}-${Math.round(Number(level)*100)}.json`);
    for(const file of files)if(!shardCache.has(file))shardCache.set(file,fetchJSON(file).catch(error=>{shardCache.delete(file);throw error;}));
    const parts=await Promise.all(files.map(file=>shardCache.get(file)));if(version!==loadVersion)return;
    if(parts.some(part=>part.schema_version!==3||!Array.isArray(part.events)||String(part.date)!==String(date)))throw Error('分片格式无效');
    shard={date:parts[0].date,available_at:parts[0].available_at,market:parts[0].market,macro_news:parts[0].macro_news||[],news:Object.assign({},...parts.map(part=>part.news||{})),movers:Object.assign({},...parts.map(part=>part.movers||{})),events:parts.flatMap(part=>part.events)};
    events=shard.events;
    for(const event of events){event.industry=stockIndustry(event.symbol);event.name=stockName(event.symbol);}
    const industries=new Map();for(const event of events)if(event.industry)industries.set(event.industry,(industries.get(event.industry)||0)+1);
    const current=$('attr-industry').value;
    $('attr-industry').innerHTML='<option value="">全部行业</option>'+[...industries.entries()].sort((a,b)=>b[1]-a[1]).map(([name,count])=>`<option value="${escapeText(name)}">${escapeText(name)}（${count}）</option>`).join('');
    if([...industries.keys()].includes(current))$('attr-industry').value=current;
    status('');applyFilters();
  }catch(error){if(version!==loadVersion)return;status(`事件分片加载失败（${error.message}）。请选择“重新加载”重试。`,true);}
}

function resetFilters(){$('attr-direction').value='down';$('attr-threshold').value='0.05';$('attr-industry').value='';$('attr-search').value='';$('attr-sort').value='magnitude';loadDate($('attr-date').value);}

async function initialize(){
  status('正在载入归因索引…');$('attr-retry').hidden=true;controls.forEach(id=>$(id).disabled=true);
  try{
    const result=await fetchJSON('data/attribution/index.json');
    if(result.schema_version!==3||!result.summary||!result.shards)throw Error('索引格式无效');
    index=result;
    const summary=index.summary,counts=index.metadata?.evidence_counts||{};
    $('attr-stock-total').textContent=number(Object.keys(index.stocks||{}).length,0);$('attr-date-total').textContent=number((summary.dates||[]).length,0);
    $('attr-event-total').textContent=number(summary.events_total,0);$('attr-anno-total').textContent=number(counts.announcements,0);$('attr-news-total').textContent=number(counts.news,0);
    const dates=[...(summary.dates||[])].sort((a,b)=>b-a);
    $('attr-date').innerHTML=dates.map(date=>`<option value="${date}">${dateText(date)}（${number(index.shards?.[String(date)]?.events,0)}）</option>`).join('');
    const population=summary.population,cal=index.calibration?.['down:0.05'];
    $('attr-calibration-note').textContent=`校准样本：${number(population,0)} 个筛查后股票日；其中严格下跌超过 5% 的 ${number(cal?.events,0)} 个，基准发生率 ${share(cal?.base_rate)}。`;
    const leadRows=key=>{const table=index.calibration?.[key];if(!table)return '';const word=key.startsWith('down')?'下跌':'上涨';
      return Object.entries(table.features).filter(([f,c])=>f.startsWith('lead_')&&(/:(down|neg)$/.test(f))===key.startsWith('down')).sort((a,b)=>(b[1].credit_ratio??0)-(a[1].credit_ratio??0)).map(([f,c])=>`<tr data-lead="${escapeText(f)}"><td>${escapeText(featureLabel(f))}</td><td class="num">${word}</td><td class="num">${number((c.events_with||0)+(c.others_with||0),0)}</td><td class="num">${share(c.event_rate_given_feature)} / ${share(table.base_rate_lead)}</td><td class="num">${finite(c.credit_ratio)?number(c.credit_ratio,2):'—'}${c.interval?`（${number(c.interval[0],2)}–${number(c.interval[1],2)}）`:''}</td><td class="num">${(c.halves||[]).map(v=>finite(v)?number(v,2):'—').join(' / ')||'—'}</td><td>${c.reason==='benchmark'?'基准':c.admitted?'计入':escapeText(index.reason_labels?.[c.reason]||'未计入')}</td></tr>`).join('');};
    const leadBody=leadRows('down:0.05')+leadRows('up:0.05');
    $('attr-lead-table').innerHTML=leadBody?`<table><thead><tr><th>开盘前信号</th><th>方向</th><th>出现的股票日</th><th>出现后的异动率 / 同期全样本</th><th>计权比值（区间）</th><th>前半段 / 后半段</th><th>结论</th></tr></thead><tbody>${leadBody}</tbody></table>`:'';
    $('attr-limitations').innerHTML=(index.metadata?.limitations||[]).map(text=>`<li>${escapeText(text)}</li>`).join('');
    controls.forEach(id=>$(id).disabled=false);
    await loadDate(dates[0]);
  }catch(error){status(`归因索引加载失败（${error.message}）。请选择“重新加载”重试。`,true);}
}

$('attr-event-list').addEventListener('click',event=>{const button=event.target.closest('[data-event-id]');if(button)selectEvent(button.dataset.eventId);});
$('attr-event-list').addEventListener('keydown',event=>{
  if(!['ArrowDown','ArrowUp'].includes(event.key)||!selected)return;event.preventDefault();
  const position=filtered.findIndex(row=>row.id===selected.id),next=filtered[position+(event.key==='ArrowDown'?1:-1)];
  if(!next)return;page=Math.floor(filtered.indexOf(next)/PAGE_SIZE);selectEvent(next.id);$('attr-event-list').querySelector(`[data-event-id="${CSS.escape(next.id)}"]`)?.focus();
});
$('attr-prev').addEventListener('click',()=>{page--;renderList();});$('attr-next').addEventListener('click',()=>{page++;renderList();});
$('attr-date').addEventListener('change',()=>loadDate($('attr-date').value));
$('attr-threshold').addEventListener('change',()=>loadDate($('attr-date').value));
for(const id of ['attr-direction','attr-industry','attr-sort'])$(id).addEventListener('change',applyFilters);
$('attr-search').addEventListener('input',applyFilters);
$('attr-reset').addEventListener('click',resetFilters);
$('attr-export').addEventListener('click',()=>{try{exportEvent();}catch(error){notify(error.message);}});
$('attr-retry').addEventListener('click',()=>index?loadDate($('attr-date').value):initialize());
window.attributionCauses={get index(){return index;},get shard(){return shard;},get events(){return events;},get filtered(){return filtered;},get selected(){return selected;},selectEvent,loadDate,filterEvents,exportPayload:()=>selected?{event:selected,calibration:index?.calibration?.[calibrationKey(selected)]}:null};
initialize();
