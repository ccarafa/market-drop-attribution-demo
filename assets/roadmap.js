const $=id=>document.getElementById(id);
const escapeText=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const finite=value=>typeof value==='number'&&Number.isFinite(value);
const number=(value,digits=2)=>finite(value)?value.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits}):'—';
const share=(value,digits=1)=>finite(value)?`${number(value*100,digits)}%`:'—';
const dateText=value=>String(value??'').replace(/^(\d{4})(\d{2})(\d{2})$/,'$1-$2-$3');
const STATUS={done:'已做到',partial:'部分做到',missing:'尚未做到'};
const REASON={below_threshold:'低于 1.5，不计入',benchmark:'基准，不计为原因'};
function status(message,error=false){$('roadmap-status').textContent=message;$('roadmap-status').hidden=!message;$('roadmap-status').dataset.error=String(error);}
async function fetchJSON(path){const response=await fetch(new URL(`../${path}`,import.meta.url));if(!response.ok)throw Error(`HTTP ${response.status}`);return response.json();}
function render(data){
  $('roadmap-generated').textContent=String(data.generated_at||'').replace('T',' ').slice(0,16);
  $('roadmap-updates').innerHTML=data.updates.map(u=>`<li><time>${escapeText(u.date)}</time><div><strong>${escapeText(u.title)}</strong><p>${escapeText(u.text)}</p></div></li>`).join('');
  const makeup=data.makeup,largest=Math.max(...makeup.rows.map(r=>r.share));
  $('roadmap-makeup-note').textContent=`共 ${number(makeup.events,0)} 个事件。每个事件的各部分相加为 100%，下面是全部事件的平均。`;
  $('roadmap-makeup').innerHTML=makeup.rows.map(r=>`<div class="makeup-row" data-makeup="${escapeText(r.name)}"><span class="makeup-name">${escapeText(r.name)}</span><span class="makeup-track"><i style="width:${Math.max(1,r.share/largest*100)}%"></i></span><span class="makeup-value">${share(r.share)}</span><span class="makeup-extra">${finite(r.credited_in)?`出现在 ${share(r.credited_in)} 的事件里`:'按幅度折算'}</span></div>`).join('');
  $('roadmap-dates').textContent=`事件很集中：${makeup.top_dates.map(t=>`${dateText(t.date)}（${number(t.events,0)} 个，当日样本中位数 ${number(t.market_median*100,2)}%）`).join('、')}两天合计占 ${share(makeup.top_dates_share)}。系统量出了“当天大家都在跌”，没有回答为什么跌。`;
  const tests=data.tests,cell=c=>`${number(c.credit,2)}${c.interval?`<small>${number(c.interval[0],2)}–${number(c.interval[1],2)}</small>`:''}`;
  $('roadmap-tests-note').textContent=`规则在看结果之前写定。含基准在内共 ${number(tests.tested,0)} 项检验，${tests.admitted?`${number(tests.admitted,0)} 项`:'没有一项'}达到计入标准。下表是 5% 阈值上的计权比值及其区间，达到 1.5 才计入原因。`;
  $('roadmap-tests').innerHTML=`<table><thead><tr><th>证据</th><th>下跌</th><th>上涨</th><th>结论</th></tr></thead><tbody>${tests.rows.map(r=>`<tr data-test="${escapeText(r.feature)}"><td>${escapeText(r.label)}</td><td class="num">${cell(r.down)}</td><td class="num">${cell(r.up)}</td><td>${r.down.admitted||r.up.admitted?'计入':escapeText(REASON[r.down.reason]||'不计入')}</td></tr>`).join('')}<tr data-test="related_shock"><td>文章共同提及的关联公司当日大幅波动（上一版计入，本版改为不计入）</td><td class="num">${number(tests.related_company.down.now,2)}<small>上一版口径 ${number(tests.related_company.down.earlier,2)}</small></td><td class="num">${number(tests.related_company.up.now,2)}<small>上一版口径 ${number(tests.related_company.up.earlier,2)}</small></td><td>低于 1.5，不计入</td></tr></tbody></table>`;
  $('roadmap-table').innerHTML=data.requirements.map(r=>`<article class="requirement" data-status="${escapeText(r.status)}"><header><h3>${escapeText(r.topic)}</h3><span class="status-pill ${escapeText(r.status)}">${escapeText(STATUS[r.status]||r.status)}</span></header><dl><dt>课题要求</dt><dd>${escapeText(r.asks)}</dd><dt>现状</dt><dd>${escapeText(r.now)}</dd><dt>现在能做</dt><dd>${escapeText(r.can_do)}</dd><dt>还缺什么</dt><dd>${escapeText(r.needs)}</dd></dl></article>`).join('');
  $('roadmap-now').innerHTML=data.doable_now.map(x=>`<li>${escapeText(x)}</li>`).join('');
  $('roadmap-needs').innerHTML=data.needs_data.map(x=>`<li><strong>${escapeText(x.item)}</strong>：${escapeText(x.why)}</li>`).join('');
  $('roadmap-bounds').innerHTML=data.boundaries.map(x=>`<li>${escapeText(x)}</li>`).join('');
}
async function initialize(){
  status('正在载入…');
  try{const data=await fetchJSON('data/roadmap.json');if(data.schema_version!==1||!Array.isArray(data.requirements))throw Error('清单格式无效');render(data);status('');window.attributionRoadmap={data};}
  catch(error){status(`进展清单加载失败（${error.message}）。`,true);}
}
initialize();
