'use strict';
let coreDcaState=null, coreDcaDraft=[], kernelJournal={run:null,actions:[]}, coreDcaEvidenceRevision='';
const coreDcaCadence={daily:'每个可扣款日',weekly:'每周',monthly:'每月'};

// Collapsible module state management
const DEFAULT_COLLAPSE_STATE = {
  kernel: true,
  alloc: false,
  recon: false,
  candidates: false,
  candidates_all: false,
  plans: false,
  order_log: false,
  focus: false,
  industries: false,
  rules: true
};
let collapseState = {...DEFAULT_COLLAPSE_STATE};
try {
  const saved = localStorage.getItem('invest_agent_6211_collapse_v2');
  if (saved) collapseState = Object.assign({}, DEFAULT_COLLAPSE_STATE, JSON.parse(saved));
} catch (_) {}

function saveCollapseState() {
  try {
    localStorage.setItem('invest_agent_6211_collapse_v2', JSON.stringify(collapseState));
  } catch (_) {}
}

function coreDcaRender(){
  const trial=data?.trial_6211||{};
  return `<section class="intro">
    <div>
      <h2>6211 · 核心定投与防御、卫星收敛试运行</h2>
      <p>先核对当前策略与数据日期，再查看当日清单；执行后由渠道流水对账。</p>
    </div>
    <span class="pill">试运行 v${esc(trial.version||'未载入')} · ${trial.registered?'已登记':'未进入策略注册表'}</span>
  </section>
  <div id="core-dca-root">正在读取本地计划与对账记录…</div>`;
}

async function coreDcaMount(){
  if(coreDcaState&&coreDcaEvidenceRevision===dataRevision){coreDcaDraw();return;}
  try{
    const [response,journalResponse]=await Promise.all([fetch('/api/core-dca'),fetch('/api/kernel-6211/actions')]);
    if(!response.ok||!journalResponse.ok)throw Error();
    const preserveDraft=coreDcaState&&!coreDcaState.locked;
    coreDcaState=await response.json();
    kernelJournal=await journalResponse.json();
    if(!preserveDraft)coreDcaDraft=coreDcaState.plans.map(p=>({...p}));
    coreDcaEvidenceRevision=dataRevision;
    coreDcaDraw();
  }catch(error){
    const root=document.querySelector('#core-dca-root');
    if(root)root.innerHTML='<div class="notice">本地计划暂时无法读取，请刷新页面重试。</div>';
  }
}

function coreDcaFundOptions(code){
  const funds=data?.funds||[];
  return funds.map(f=>`<option value="${esc(f.code)}" ${f.code===code?'selected':''}>${esc(f.code)} · ${esc(f.name)}</option>`).join('')+(code&&!funds.some(f=>f.code===code)?`<option value="${esc(code)}" selected>${esc(code)} · 监控目录未收录</option>`:'');
}

function coreDcaDayInput(p,i){
  const disabled=coreDcaState?.locked?'disabled':'';
  if(p.cadence==='daily')return '<span class="muted">按渠道实际扣款日</span>';
  if(p.cadence==='weekly')return `<select data-dca-day="${i}" aria-label="每周定投日" ${disabled}>${['一','二','三','四','五'].map((label,n)=>`<option value="${n+1}" ${p.day===n+1?'selected':''}>周${label}</option>`).join('')}</select>`;
  return `<select data-dca-day="${i}" aria-label="每月定投日" ${disabled}>${Array.from({length:28},(_,n)=>`<option value="${n+1}" ${p.day===n+1?'selected':''}>${n+1} 日</option>`).join('')}</select>`;
}

const satelliteGroups={
  technology:'科技与TMT',
  advanced_manufacturing:'先进制造与电新',
  healthcare:'医药医疗',
  consumption:'大消费与家电',
  cyclical_resources:'周期与战略资源',
  financials_real_estate:'大金融与地产',
  utilities_infrastructure:'公用基建与高股息',
  industrial_security:'军工与产业安全',
  agriculture:'农林牧渔'
};

function stageBadge(sig){
  if(sig?.status==='blocked_identity')return badge('身份核验隔离','bad');
  if(sig?.status==='blocked_channel')return badge('渠道待刷新','warn');
  if(sig?.status==='stale_nav')return badge('净值待更新','warn');
  if(!sig||sig.status==='pending_bootstrap')return badge('数据不足','warn');
  if(sig.stage==='stage2_entry_confirmed')return badge(sig.research_only?'🟢 低位修复形态':'🟢 入场信号已满足','good');
  if(sig.stage==='stage1_trough_watch')return badge('🟡 入场条件未齐','warn');
  if(sig.stage==='zombie_filtered_watch')return badge('⚪ 波动或趋势不达标','');
  if(sig.stage==='overbought_alert')return badge('🔴 暂停追涨','bad');
  return badge('⚪ 未触发低位信号','');
}

function calcOddsScore(s){
  const value=Number(s?.odds_score);
  return s?.status==='ready' && Number.isFinite(value) ? value : null;
}

function formatFeeRule(route){
  const f=route.fee_rule;
  if(f&&f.redemption_fee_tiers&&f.redemption_fee_tiers.length){
    const buyPct=f.discounted_first_tier_purchase_fee_rate!=null?(Number(f.discounted_first_tier_purchase_fee_rate)*100).toFixed(2)+'%':'—';
    const tiers=f.redemption_fee_tiers.map(t=>`${t.label}:${t.rate_display}`).join(' / ');
    const zeroDays=f.zero_redemption_fee_min_holding_days!=null?`≥${f.zero_redemption_fee_min_holding_days}天免赎费`:`最低${(Number(f.lowest_redemption_fee_rate||0)*100).toFixed(2)}%`;
    return `<strong>申购折后 ${esc(buyPct)} · ${esc(zeroDays)}</strong><br><span class="muted">赎回阶梯：${esc(tiers)}（买${esc(f.buy_confirm_timing||'T+1')}/到账${esc(f.sell_arrival_timing||'T+3')}）</span>`;
  }
  return `${esc(route.evidence_status||'')}<br><span class="muted">${esc(route.limitation||'')}</span>`;
}

// Collapsible Panel Component Generator
function collapsiblePanel(id, title, badgesHtml, bodyHtml, subtitle='') {
  const isCollapsed = !collapseState[id];
  return `
    <section class="panel collapsible-panel ${isCollapsed ? 'is-collapsed' : ''}" data-collapse-id="${id}">
      <div class="collapsible-head" data-toggle-collapse="${id}" role="button" tabindex="0" aria-expanded="${!isCollapsed}">
        <div class="collapsible-title-wrap">
          <span class="collapsible-chevron">▼</span>
          <div class="collapsible-title-text">
            <h2>${title}</h2>
            ${subtitle ? `<small>${subtitle}</small>` : ''}
          </div>
        </div>
        <div class="collapsible-badges">
          ${badgesHtml}
          <span class="collapsible-toggle-hint">${isCollapsed ? '点击展开' : '点击收起'}</span>
        </div>
      </div>
      <div class="collapsible-body">
        ${bodyHtml}
      </div>
    </section>
  `;
}

// Top Toolbar for section toggles & expansion modes
function dcaViewToolbar() {
  const isAllOpen = ['alloc','recon','candidates','plans','focus','industries','rules'].every(k => collapseState[k]);
  const isCompact = collapseState.rules && collapseState.kernel && !collapseState.alloc && !collapseState.recon && !collapseState.candidates && !collapseState.plans && !collapseState.focus && !collapseState.industries;
  return `
    <div class="dca-view-toolbar">
      <div class="dca-view-pills">
        <span class="muted" style="font-weight:600">模块快速导航：</span>
        <button data-quick-toggle="alloc" class="${collapseState.alloc?'is-open':''}">🎯 仓位观察 ${collapseState.alloc?'▾':'▸'}</button>
        <button data-quick-toggle="recon" class="${collapseState.recon?'is-open':''}">🧾 对账与流水 ${collapseState.recon?'▾':'▸'}</button>
        <button data-quick-toggle="candidates" class="${collapseState.candidates?'is-open':''}">🏆 卫星评分 ${collapseState.candidates?'▾':'▸'}</button>
        <button data-quick-toggle="plans" class="${collapseState.plans?'is-open':''}">📋 定投登记 ${collapseState.plans?'▾':'▸'}</button>
        <button data-quick-toggle="focus" class="${collapseState.focus?'is-open':''}">🧭 研究方向 ${collapseState.focus?'▾':'▸'}</button>
        <button data-quick-toggle="industries" class="${collapseState.industries?'is-open':''}">📡 31行业雷达 ${collapseState.industries?'▾':'▸'}</button>
        <button data-quick-toggle="rules" class="${collapseState.rules?'is-open':''}">📖 使用边界 ${collapseState.rules?'▾':'▸'}</button>
      </div>
      <div class="dca-view-actions">
        <button data-expand-all="${isAllOpen ? 'false' : 'true'}" style="font-weight:600">${isAllOpen ? '全部收起' : '全部展开'}</button>
        <button data-compact-view="true" class="${isCompact?'is-open':''}">恢复精简视图（收起长表）</button>
      </div>
    </div>
  `;
}

// Trade Reconciliation Data Helper
function getTradeReconData() {
  const tr=data?.trade_reconciliation;
  const month=String(data?.generated_at||'').slice(0,7);
  return tr?.status==='connected' && tr.month===month ? tr : null;
}

let managedBudget=0;

function managedAllocationPanel(){
  const snap=data?.portfolios?.[0],positions=snap?.positions||[];
  const fundMap=new Map((data?.funds||[]).map(f=>[f.code,f]));
  let core=0,bond=0,gold=0,satellite=0,unclassified=0;
  for(const pos of positions){
    const value=Number(pos.market_value);
    if(!Number.isFinite(value)||value<0)continue;
    if(pos.fund_code==='006932')bond+=value;
    else if(pos.fund_code==='000216')gold+=value;
    else {
      const bucket=fundMap.get(pos.fund_code)?.position_bucket;
      if(bucket==='核心仓')core+=value;
      else if(bucket==='卫星仓')satellite+=value;
      else unclassified+=value;
    }
  }
  const total=core+bond+gold+satellite+unclassified;
  const pct=v=>total>0?(v/total*100).toFixed(1)+'%':'—';
  const trial=data?.trial_6211||{};
  const budget=Math.max(0,Math.min(Number(trial.discretionary_max_cny)||2000,Number(managedBudget)||0));
  const body=`
    <p class="muted">下列比例仅按最新已确认基金市值计算，不计钱包与待确认订单；与内核含现金的账户比例口径不同。目标规则统一见页首。</p>
    <div class="metrics" style="margin:12px 0">
      ${metric('核心仓',pct(core),'已确认基金市值')}
      ${metric('债券',pct(bond),'006932')}
      ${metric('黄金',pct(gold),'000216')}
      ${metric('卫星仓',pct(satellite),'已确认基金市值')}
    </div>
    ${unclassified>0?`<p class="muted">另有 ¥${money(unclassified)} 持仓未纳入上述四类，请先核对基金分类。</p>`:''}
    <p class="muted">持仓快照：${time(snap?.as_of)}。比例随价格和渠道定投变化；钱包中预留给核心扣款的资金不计入仓位。</p>
    <label for="managed-budget-input">本月明确可用的机动预算（0–${esc(trial.discretionary_max_cny??2000)} 元）：</label>
    <input id="managed-budget-input" type="number" min="0" max="${esc(trial.discretionary_max_cny??2000)}" step="100" value="${budget}" style="width:120px;min-width:0">
    <p class="muted">当前输入 ¥${money(budget)} 仅用于记录讨论口径，不会生成订单，也不会根据目标缺口自动动用钱包。默认 0 元；实际申购还需单独核对可用余额、产品规则、风险与逐笔批准。</p>
  `;
  return collapsiblePanel('alloc','🎯 6211 仓位观察与预算口径',badge('研究观察','warn'),body,'先核实真实可用预算，再讨论防御与卫星动作');
}

// Module 2: Trade Reconciliation & Progress Panel
function tradeReconciliationPanel(){
  const tr=getTradeReconData(),snap=data?.portfolios?.[0];
  if(!tr)return collapsiblePanel('recon','🧾 本月定投与交易对账',badge('未取得本月归档','warn'),
    '<p>本月渠道交易记录尚未完成只读采集与归档。页面无法判断已扣金额、待确认金额或剩余可用预算；请先完成每日持仓与交易采集。</p>',
    '没有本月事实时不沿用上月数字');
  const orders=tr.recent_orders||[],byFund=tr.by_fund||[];
  const body=`
    <p class="muted">来自 ${esc(tr.source||'本地交易归档')}；交易归档月 ${esc(tr.month)}，持仓快照 ${time(tr.snapshot_as_of||snap?.as_of)}。已受理金额包含待确认订单，不等于已确认份额，也不能直接推算钱包可动用余额。</p>
    <div class="metrics" style="margin:12px 0">
      ${metric('定投受理',`¥ ${money(tr.aip_cny)}`,`${Number(tr.active_order_count)||0} 笔有效订单中定投部分`)}
      ${metric('其他申购受理',`¥ ${money(tr.buy_cny)}`,'包括非定投申购')}
      ${metric('待确认',`¥ ${money(tr.pending_cny)}`,`${Number(tr.pending_order_count)||0} 笔在途`)}
      ${metric('已确认订单',String(Number(tr.confirmed_order_count)||0),'订单数，不代表已确认金额')}
    </div>
    ${byFund.length?table(['基金','定投受理','其他申购受理','待确认','订单数','最近受理日'],byFund.map(f=>`<tr><td>${esc(f.fund_code)} ${esc(f.fund_name||'')}</td><td class="num">¥ ${money(f.aip_cny)}</td><td class="num">¥ ${money(f.buy_cny)}</td><td class="num">¥ ${money(f.pending_cny)}</td><td class="num">${esc(f.order_count)}</td><td>${date(f.latest_accept_date)}</td></tr>`)):'<p class="muted">尚无逐基金交易明细。</p>'}
    ${orders.length?`<details><summary>查看最近 ${orders.length} 笔脱敏订单</summary>${table(['受理日','基金','类型','申请金额','状态'],orders.slice(0,40).map(o=>`<tr><td>${date(o.accept_date)}</td><td>${esc(o.fund_code)} ${esc(o.fund_name||'')}</td><td>${esc(o.trade_type_label||o.sub_type_label||'—')}</td><td class="num">¥ ${money(o.amount_cny)}</td><td>${esc(o.status==='pending_confirmation'?'待确认':o.status||'未提供')}</td></tr>`))}</details>`:''}
  `;
  return collapsiblePanel('recon','🧾 本月定投与交易对账',badge(`归档月 ${tr.month}`,'good'),body,'只读渠道交易归档；不把计划金额当作实际扣款');
}

// Module 3: Satellite Odds Ranking Panel
function satelliteCandidatePanel(){
  if(data?.satellite_industries?.observation_only&&!data?.satellite_industries?.research_scoring_enabled)return satellitePoolPanel();
  const allRoutes=[...(data?.satellite_industries?.candidate_routes||[])].sort((a,b)=>(calcOddsScore(b.signal)??-1)-(calcOddsScore(a.signal)??-1)||a.fund_code.localeCompare(b.fund_code));
  const showAll = collapseState.candidates_all;
  const routes = showAll ? allRoutes : allRoutes.slice(0, 5);

  const top1 = allRoutes[0]?.signal;
  const topScore = calcOddsScore(top1)?.toFixed(2) ?? '—';
  const stage2Count = allRoutes.filter(r => r.signal?.stage === 'stage2_entry_confirmed').length;
  const stage1Count = allRoutes.filter(r => r.signal?.stage === 'stage1_trough_watch').length;

  const badges = `
    ${badge(`二阶段企稳: ${stage2Count} 只`, stage2Count > 0 ? 'good' : '')}
    ${badge(`一阶段入坑: ${stage1Count} 只`, stage1Count > 0 ? 'warn' : '')}
    ${badge(`榜首得分: ${topScore} 分`, 'good')}
    ${badge(`候选池: ${allRoutes.length} 只`)}
  `;

  const body = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;flex-wrap:wrap;gap:8px">
      <span class="muted">统一全球19条研究排序：回撤25% + RSI衰竭20% + 右侧修复15% + 200日弹性25% + 200日强弱15%。至少201条净值才评分；分数不是上涨概率。渠道和日额度另行核验，评分不直接生成买入清单。</span>
      <button class="sub-drawer-btn" data-toggle-candidates-all="true" style="margin-top:0">
        ${showAll ? `▲ 仅看 Top-5 领跑标的` : `▼ 展开全部 ${allRoutes.length} 只候选路线`}
      </button>
    </div>

    ${allRoutes.length ? `${table(
      ['基金','赛道主题','研究形态','研究评分','最新净值 / RSI13 / 60日回撤 / 谷底反弹 / 200日弹性','当前操作资格','历史渠道规则快照'],
      routes.map((route,idx)=>{
        const s=route.signal||{},sc=calcOddsScore(s);
        const scoreText=sc!=null?`<span class="satellite-score">${sc.toFixed(2)} <small>/ 100 分</small></span><br><span class="muted">观察排序 #${idx+1}</span>`:`<span class="muted">未评分 · ${Number(s.observations)||0} 条净值</span>`;
        const volText=s.vol_200d_pct!=null?` · 200日波动 ${Number(s.vol_200d_pct).toFixed(1)}% (${s.anti_zombie_pass?'弹性合格':'防僵尸过滤'})`:'';
        const metricText=s.status==='ready'?`净值 ${Number(s.nav).toFixed(4)} (${esc(s.nav_date)})<br><strong>RSI13: ${Number(s.rsi_13).toFixed(1)}</strong> (谷底 ${Number(s.min_rsi_60d).toFixed(1)}) · 60日回撤: ${Number(s.dd_60d_pct).toFixed(1)}% · <strong>距低点反弹: +${Number(s.rebound_from_trough_pct).toFixed(1)}%</strong>${volText}`:'本地净值不足，暂不打分';
        const c=route.channel_verification||{};
        const channelText=!c.current?'渠道待刷新':!c.daily_capacity_verified_current?'日额度待确认':'渠道快照已核验 · 操作准入待审';
        return `<tr><td><strong>${esc(route.fund_code)}</strong><br>${esc(route.fund_name)}</td><td>${esc(route.theme)}</td><td>${stageBadge(s)}</td><td class="num">${scoreText}</td><td>${metricText}</td><td>${badge(channelText,'warn')}</td><td>${formatFeeRule(route)}</td></tr>`;
      })
    )}` : empty('尚无场外基金研究路线。')}

    <p class="muted" style="margin-top:10px">
      <strong>观察口径：</strong>低位后回升与五维研究分数用于候选排序；v2.1 收敛试运行包含防僵尸门禁、同赛道单月去重、单只 7.5% 上限、二档止盈与三合一清仓复核。费率快照核验于 ${date(data?.satellite_industries?.fee_rules_observed_at)}，手动申赎前仍需核对持仓批次、实时渠道规则与可用资金。
    </p>
    ${data?.satellite_industries?.research_scoring_enabled?`<details><summary>查看行业分组与对照标的</summary>${satellitePoolPanel('candidate_catalog')}</details>`:''}
  `;

  return collapsiblePanel(
    'candidates',
    `🏆 卫星仓 · ${allRoutes.length} 只候选基金研究评分`,
    badges,
    body,
    showAll ? `当前显示全部 ${allRoutes.length} 只路线` : `当前显示评分前 5 只 · 可展开查看全部 ${allRoutes.length} 只`
  );
}

function satellitePoolPanel(panelId='candidates'){
  const pool=data?.satellite_industries||{},routes=pool.candidate_routes||[],groups=pool.focus_themes||[];
  const allRefs=pool.reference_routes||[],forwardRefs=allRefs.filter(r=>r.observation_kind==='forward_only');
  const roles={representative:'观察路线',alternative_share:'同基金另一份额',alternative_index:'并列指数路线'};
  const clusters={technology_hardware:'科技硬件',technology_software:'软件',new_energy:'新能源',strategic_metals:'战略金属',industrial_security:'军工',agriculture:'农业',capital_markets:'资本市场',consumption:'消费',healthcare:'医疗大类'};
  const categories=pool.sector_categories?.length?pool.sector_categories:Object.entries(clusters).map(([id,name])=>({id,name}));
  const rows=[];
  for(const category of categories){
    const children=[...groups.filter(g=>routes.some(r=>r.group_id===g.id&&r.risk_cluster===category.id)),
      ...forwardRefs.filter(r=>r.sector_category_id===category.id).map(r=>({name:r.subdirection,forward:r}))];
    children.forEach((group,index)=>{
      const members=routes.filter(r=>r.group_id===group.id);
      const major=index===0?`<td rowspan="${children.length}"><strong>${esc(category.name)}</strong>${category.note?`<br><small>${esc(category.note)}</small>`:''}</td>`:'';
      if(group.forward){
        const r=group.forward;
        rows.push(`<tr>${major}<td><strong>${esc(group.name)}</strong><br>${badge('前瞻观察','warn')}</td><td><strong>${esc(r.fund_code)}</strong> ${esc(r.fund_name)}</td><td>不进入轮动候选</td><td>${esc(r.reason)}</td><td>费用待补证；历史短，暂不评分</td></tr>`);
        return;
      }
      const funds=members.map(r=>`<p><strong>${esc(r.fund_code)}</strong> ${esc(r.fund_name)}<br><small>${esc(roles[r.route_role]||'观察路线')} · ${esc(r.vehicle_kind||'ETF联接')} · ${esc(r.region||'地域待核验')}</small>${r.rotation_route_status==='c_identity_review_pending'?`<br>${badge('暂留A · C类身份/基准待补证','warn')}`:r.rotation_route_status==='c_fee_review_pending'?`<br>${badge('暂留A · C类费用待补证','warn')}`:''}<br><small>基准：${esc(r.tracking_benchmark||'待核验')}</small></p>`).join('');
      const channel=members.map(r=>{const c=r.channel_verification||{};return `<p>${esc(r.fund_code)} ${badge(c.current&&['open','limited'].includes(c.status)?(c.status==='limited'?'当前限购可申购':'当前可申购'):'渠道待刷新',c.current?'good':'warn')}<br>起购 ¥${money(c.minimum_purchase_cny)}${r.minimum_daily_capacity_cny?`<br>快照剩余日容量 ¥${money(c.observed_remaining_daily_capacity_cny)}（${c.current?'≥1000已核验':'核验已过期'}）`:`<br>${badge('区域备选 · 日额度≥1000待确认','warn')}`}<br>${time(c.observed_at)}</p>`;}).join('');
      const fees=members.map(r=>`<p><strong>${esc(r.fund_code)}</strong><br>${formatFeeRule(r)}</p>`).join('');
      rows.push(`<tr>${major}<td><strong>${esc(group.name)}</strong></td><td>${funds}</td><td>${channel}</td><td>${esc(group.proxy_scope)}</td><td>${fees}</td></tr>`);
    });
  }
  const refs=allRefs.filter(r=>r.observation_kind!=='forward_only');
  const body=`<p class="notice">统一全球19条路线；行业分组用于组织观察，不拆成不同回测池。${pool.research_scoring_enabled?'研究评分已恢复，分数与当日操作资格分开显示。':'当前为研究观察目录。'}未知或技术上限不视为不限购。ETF联接与主动QDII分别标注，全球名称不等于纯海外持仓。同一基金仅保留一种份额。</p>
    ${table(['行业大类','观察方向','唯一份额路线','同花顺核验','代表范围与边界','渠道费用快照'],rows)}
    <p class="muted">观察池发布于 ${time(pool.channel_verified_at)}；各路线核验时间见表内，跨日需刷新。未单独披露的基金日限额保持未知。</p>
    <details><summary>查看 ${refs.length} 只分类对照标的</summary>${table(['所属类别','观察方向','基金','保留原因'],refs.map(r=>`<tr><td>${esc(r.sector_category_name||'对照')}</td><td>${esc(r.subdirection||'对照')}</td><td>${esc(r.fund_code)} ${esc(r.fund_name)}</td><td>${esc(r.reason)}</td></tr>`))}</details>`;
  return collapsiblePanel(panelId,'卫星行业观察池',`${badge(`${categories.length} 个大类`)} ${badge(`${groups.length} 个观察方向`)} ${badge(`${routes.filter(r=>r.daily_capacity_threshold_verified).length} 只曾核验容量`)} ${badge(`${routes.filter(r=>r.observation_tier==='regional_capacity_pending').length} 只待额度`,'warn')} ${badge(`${forwardRefs.length} 只前瞻观察`,'warn')}`,body,'按行业大类与子方向分组 · 同一基金只选一个份额');
}

// Module 4: Core DCA Plan Registry Panel
function coreDcaPlanPanel(){
  const snap=data?.portfolios?.[0],positions=new Map((snap?.positions||[]).map(p=>[p.fund_code,p]));
  const disabled=coreDcaState?.locked?'disabled':'';

  let totalMonthlyEst = 0;
  for (const p of coreDcaDraft) {
    const amt = Number(p.amount_cny) || 0;
    if (p.cadence === 'daily') totalMonthlyEst += amt * 21;
    else if (p.cadence === 'weekly') totalMonthlyEst += amt * 4.3;
    else totalMonthlyEst += amt;
  }

  const badges = `
    ${badge(coreDcaState?.locked ? '🔒 已锁定' : '🔓 编辑中', coreDcaState?.locked ? 'good' : 'warn')}
    ${badge(`共 ${coreDcaDraft.length} 项计划`)}
    ${badge(`预估月投入 ≈ ¥${money(totalMonthlyEst)}`)}
  `;

  const body = `
    <p class="muted">这是在同花顺 App 里真实设置的定投计划本地登记簿。金额为每次定投金额；日期只记录你在同花顺选择的扣款日。遇节假日或限购顺延。</p>
    <div style="margin:10px 0 14px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
      <span class="dca-lock-status">${coreDcaState?.locked?'🔒 已锁定：先解锁才能修改本地登记。':'🔓 编辑中：保存后可锁定，避免误改。'}</span>
      <span class="muted">${coreDcaState?.saved_at?`上次保存：${time(coreDcaState.saved_at)} · 修订版本 ${coreDcaState.revision}`:'尚未登记计划'}</span>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>基金</th><th>频率</th><th>扣款日</th><th>每次金额 / 元</th><th>最新持仓市值</th><th>操作</th></tr>
        </thead>
        <tbody>
          ${coreDcaDraft.map((p,i)=>{
            const held=positions.get(p.fund_code);
            return `<tr>
              <td><select data-dca-fund="${i}" aria-label="基金" ${disabled}>${coreDcaFundOptions(p.fund_code)}</select></td>
              <td><select data-dca-cadence="${i}" aria-label="定投频率" ${disabled}>${Object.entries(coreDcaCadence).map(([key,label])=>`<option value="${key}" ${p.cadence===key?'selected':''}>${label}</option>`).join('')}</select></td>
              <td>${coreDcaDayInput(p,i)}</td>
              <td><input data-dca-amount="${i}" aria-label="每次定投金额" type="number" min="1" max="5000" step="0.01" value="${esc(p.amount_cny??'')}" ${disabled}></td>
              <td class="num">${held?`¥ ${money(held.market_value)}`:'快照未持有'}</td>
              <td><button data-dca-remove="${i}" aria-label="移除此计划" ${disabled}>移除</button></td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>
    </div>
    <div class="dca-actions">
      <button data-dca-add ${disabled}>＋ 添加基金计划</button>
      <button data-dca-save class="dca-primary" ${disabled}>保存本地登记</button>
      <button data-dca-lock="${coreDcaState?.locked?'false':'true'}">${coreDcaState?.locked?'🔓 解锁编辑':'🔒 锁定计划'}</button>
    </div>
    <p class="muted">持仓市值取自 ${time(snap?.as_of)} 的渠道快照；计划是人工登记，不会更改同花顺。新增或改动基金前请核对实际渠道计划。</p>
  `;

  return collapsiblePanel(
    'plans',
    '📋 核心仓（60%）· 同花顺定投计划登记簿',
    badges,
    body,
    coreDcaState?.locked ? '已锁定保护 · 点击展开查看或修改' : '编辑中 · 记得点击保存并锁定'
  );
}

// Module 5: 11 Focus Themes
function satelliteFocusPanel(){
  const focus=data?.satellite_industries?.focus_themes||[];
  const industryNames=new Map((data?.satellite_industries?.items||[]).map(item=>[item.code,item.name]));

  const badges = `
    ${badge(`${focus.length} 个观察方向`)}
    ${badge(`共享 0~15% 卫星仓上限`)}
  `;

  const body = `
    <p class="muted">观察方向是主题标签，不等于可交易基金池；多个主题可能高度重叠。卫星总仓位研究上限为 15%，未触发或规则未批准时释放至短债蓄水池，不预设转入哪只基金。</p>
    ${focus.length ? `${table(
      ['观察方向','对应申万一级行业','本地场外基金研究代理','代理边界'],
      focus.map(theme=>`<tr>
        <td><strong>${esc(theme.name)}</strong></td>
        <td>${theme.industry_codes.map(code=>esc(industryNames.get(code)||code)).join('、')}</td>
        <td>${theme.local_proxy_funds.length?theme.local_proxy_funds.map(esc).join('、'):'暂无'}</td>
        <td>${esc(theme.proxy_scope)}</td>
      </tr>`)
    )}` : empty('尚未登记重点研究方向。')}
  `;

  return collapsiblePanel(
    'focus',
    `🧭 卫星仓 · ${focus.length} 个观察方向`,
    badges,
    body,
    '主题研究与产品路线分开核验'
  );
}

// Module 6: 31 Industry Crowding Radar
function satelliteIndustryPanel(){
  const watch=data?.satellite_industries,items=watch?.items||[];
  const sorted=[...items].sort((a,b)=>(a.crowding??999)-(b.crowding??999));

  const badges = `
    ${badge(`申万一级 31 行业`)}
    ${badge('背景数据，不是交易信号')}
  `;

  const body = `
    <p class="muted">${esc(watch?.source||'本地校验仓')}。行业拥挤度用于研究背景，不能单独触发申购或赎回。每行显示自身观察日期；旧数据仅供历史参考。</p>
    ${sorted.length ? `${table(
      ['申万行业','所属领域','综合拥挤度','20周动量分位','换手分位','观察日','映射基金路线'],
      sorted.map(item=>{
        const age=item.observation_date?Math.floor((new Date(data.generated_at)-new Date(`${item.observation_date}T00:00:00+08:00`))/86400000):Infinity;
        const freshness=age>10?badge('旧数据','warn'):badge('已归档','good');
        const cVal=item.crowding==null?'—':Number(item.crowding).toFixed(2)+'%';
        const mVal=item.momentum_pct==null?'—':Number(item.momentum_pct).toFixed(1)+'%';
        const tVal=item.turnover_pct==null?'—':Number(item.turnover_pct).toFixed(1)+'%';
        const funds=(item.proxy_funds||[]).length?item.proxy_funds.map(esc).join('、'):'<span class="muted">仅宏观宽度观察</span>';
        return `<tr>
          <td><strong>${esc(item.name)}</strong> <span class="muted">(${esc(item.code)})</span></td>
          <td>${esc(satelliteGroups[item.exposure_group]||item.exposure_group)}</td>
          <td><strong>${cVal}</strong></td>
          <td>${mVal}</td>
          <td>${tVal}</td>
          <td>${date(item.observation_date)} ${freshness}</td>
          <td>${funds}</td>
        </tr>`;
      })
    )}` : empty('尚未建立卫星行业观察池。')}
  `;

  return collapsiblePanel(
    'industries',
    '📡 卫星仓 · 申万一级 31 行业全景拥挤度雷达',
    badges,
    body,
    '按低拥挤度排序 · 请核对观察日期'
  );
}

// Module 7: Rules & Verification Memo
function rulesPanel(){
  const trial=data?.trial_6211||{};
  const r=trial.rules||{},c=trial.capital||{},a=r.target_total_pct||{},g=r.gold_regime||{},s=r.satellite_entry||{},z=s.anti_zombie_gate||{},p=r.satellite_profit_and_exit_lifecycle||{},x=p.four_in_one_exit||p.three_in_one_exit||{},h=g.overheat_harvest||{},b=r.core_deep_value_review||{};
  const v=value=>value==null?'未记载':esc(value);
  const band=value=>Array.isArray(value)?value.map(v).join('–'):'未记载';
  const allocationLabels={sp500:'标普500',csi300:'沪深300',us_growth:'美股成长/纳指',sp100:'标普100',ftse100:'富时100',dividend:'红利'};
  const allocation=Object.entries(r.core_pct||{}).map(([key,value])=>`${esc(allocationLabels[key]||key)} ${v(value)}%`).join('、');
  const erpRegimes=r.erp_coupled_non_core_regimes||{};
  const regimeLabels={low_odds_expensive:'估值偏贵',neutral:'估值中性',high_odds_cheap:'估值偏低'};
  const capText=Object.keys(erpRegimes).length?Object.entries(erpRegimes).map(([key,value])=>`${esc(regimeLabels[key]||key)}：总上限 ${v(value.satellite_total_cap_pct)}%、单只 ${v(value.satellite_single_cap_pct)}%`).join('；'):`单只上限 ${v(s.single_fund_cap_pct)}%、总上限 ${v(s.maximum_portfolio_weight_pct)}%`;
  const rebound=s.dynamic_rebound_by_csi300_erp;
  const reboundText=rebound?.enabled?`ERP ≥${v(rebound.high_odds_erp_threshold_pct)}% 时反弹 ≥${v(rebound.high_odds_rebound_pct)}%，ERP ≤${v(rebound.low_odds_erp_threshold_pct)}% 时 ≥${v(rebound.low_odds_rebound_pct)}%，中性或缺失时 ≥${v(rebound.neutral_or_missing_rebound_pct)}%`:`反弹 ≥${v(s.minimum_rebound_pct)}%`;
  const goldRelationship=g.decoupled_from_equity_erp?`MA${v(g.trend_ma_days)} 上方且RSI <${v(g.overbought_rsi_min)} 时锚定 ${v(g.midpoint_pct)}% 固态中枢，月末闲置结余优先补齐（上限 ¥${v(g.monthly_accumulation?.monthly_buy_cap_cny||1200)}，已彻底解耦卫星与股票ERP）；`:(g.decoupled_from_satellite?`MA${v(g.trend_ma_days)} 上方且RSI ≤${v(g.dip_accumulate_rsi_max)} 时回调吸筹；已取消卫星仓位挤占黄金的规则。`:(g.yield_to_satellite_when_satellite_pct_at_least!=null?`MA${v(g.trend_ma_days)} 上方且RSI ≤${v(g.dip_accumulate_rsi_max)} 时回调吸筹；卫星 ≥${v(g.yield_to_satellite_when_satellite_pct_at_least)}% 时让渡新增资金。`:`MA${v(g.trend_ma_days)} 上方且RSI ≤${v(g.dip_accumulate_rsi_max)} 时回调吸筹；`));
  const addProtection=s.objective_right_side_trend_protection?.forbid_adding_to_any_existing_position_below_ma20?'任何已有持仓在MA20下方均不补仓。':'持仓已达5%且在MA20下方时不补仓。';
  const exitText=p.four_in_one_exit?`涨幅 ≥${v(x.ma20_trailing_profit_lock_arm_runup_pct)}% 后启用MA20跟踪保护，跌破MA20且近20日回撤 ≥${v(x.ma20_trailing_profit_lock_pullback_min_pct)}% 时核验退出；未止盈仓位持有满30天、跌破MA20且回撤 ≥${v(x.unharvested_30d_downtrend_ma20_breakdown_pullback_min_pct)}% 时核验止损。`:`止盈后跌破MA20且近20日回撤 ≥${v(x.post_harvest_ma20_breakdown_pullback_min_pct)}% 时核验退出。`;
  const mismatch=(kernelJournal.summary||data?.kernel_6211)?.warnings?.filter(w=>w.code==='rebound_gate_mismatch')||[];
  const body=`<p><strong>6211 运行配置 v${esc(data?.strategies?.runtime_6211_version||'未知')}</strong> · 登记规格 v${esc(trial.version||'未载入')} · ${trial.registered?'已登记人工试运行':'登记状态待核对'}。核心由同花顺定投，主动申赎由你手动执行。</p>
    ${Object.keys(r).length?table(['部分','当前机器规格'],[
      `<tr><td><strong>核心定投</strong></td><td>目标 ${v(a.core)}%；${allocation||'分配未记载'}。日/周/月计划以本页定投登记簿和渠道实际扣款为准，登记不会修改同花顺。</td></tr>`,
      `<tr><td><strong>现金与短债</strong></td><td>月度总现金流研究假设 ¥${v(c.monthly_total_cashflow_cny)}；常设钱包缓冲目标 ¥${v(c.wallet_buffer_target_cny)}，用于月末归集时保留流动性。盘中可用于策略信号，核心剩余定投预留单独保护。006932 短债区间 ${band(a.bond_band)}%，月末归集闲置现金与回款；需提取时优先核对持有满30天的份额。</td></tr>`,
      `<tr><td><strong>核心低位增配</strong></td><td>候选单次 ¥${v(b.candidate_amount_cny)}，同市场冷却 ${v(b.market_cooldown_days)} 天。A股须同时满足 ERP ≥${v(b.csi300_erp_min_pct)}%、60日回撤 ≥${v(b.csi300_60d_drawdown_min_pct)}%、谷底RSI ≤${v(b.csi300_trough_rsi_max)}；美股为回撤 ≥${v(b.us_sp500_60d_drawdown_min_pct)}%、谷底RSI ≤${v(b.us_sp500_trough_rsi_max)}；两者均要求反弹 ${band(b.rebound_band_pct)}%。</td></tr>`,
      `<tr><td><strong>黄金</strong></td><td>000216 区间 ${v(g.floor_pct)}–${v(g.ceiling_pct)}%，底仓 ${v(g.floor_pct)}%。${goldRelationship}月末仓位 >${v(h.trigger_weight_pct_above)}% 且RSI ≥${v(h.trigger_rsi13_min)}，将超出 ${v(h.target_weight_after_harvest_pct)}% 的合格份额回流短债，持有须满 ${v(h.minimum_holding_days)} 天。</td></tr>`,
      `<tr><td><strong>卫星入场</strong></td><td>${v(s.candidate_pool_size)} 只候选（${s.orthogonal_theme_groups?`${v(s.orthogonal_theme_groups)} 个正交主题组，` : ''}${s.max_concurrent_satellite_positions?`最多同时持有 ${v(s.max_concurrent_satellite_positions)} 只，` : ''}观察 ${v(s.trough_window_days)} 日低位）：回撤参考 ${v(s.minimum_drawdown_pct)}%、谷底RSI参考 ${v(s.trough_rsi_max)}；${reboundText}。${s.maximum_entry_rebound_pct!=null?`入场反弹不超过 ${v(s.maximum_entry_rebound_pct)}%、RSI不超过 ${v(s.maximum_entry_rsi13)}；`:''}200日年化波动 ≥${v(z.minimum_200d_annualized_volatility_pct)}%、收益 ≥${v(z.minimum_200d_return_pct)}%；合格后按五维分排序、同赛道及孪生高相关组去重，单月最多2只、单只每月最多买1次；${s.score_tiered_tranche_sizing?`分档单笔 ¥${v(s.score_tiered_tranche_sizing.base_tranche_cny)} / ¥${v(s.score_tiered_tranche_sizing.medium_conviction_tranche_cny)} / ¥${v(s.score_tiered_tranche_sizing.high_conviction_tranche_cny)}；`:''}${capText}。${s.objective_right_side_trend_protection?.require_above_ma20_when_200d_return_negative?'200日收益为负时须站上MA20。':''}${addProtection}</td></tr>`,
      `<tr><td><strong>卫星止盈与退出</strong></td><td>常规档：持有 ≥${v(p.normal_holding_days_min)} 天、涨幅 ≥${v(p.normal_runup_pct)}%、RSI ≥${v(p.normal_rsi_min)}${p.normal_net_gain_min_pct!=null?`、净浮盈 ≥${v(p.normal_net_gain_min_pct)}%`:''}；极端档：持有 ≥${v(p.extreme_holding_days_min)} 天、涨幅 ≥${v(p.extreme_runup_pct)}%、RSI ≥${v(p.extreme_rsi_min)}${p.extreme_net_gain_min_pct!=null?`、净浮盈 ≥${v(p.extreme_net_gain_min_pct)}%`:''}；须另核验批次费用，符合后赎回 ${p.candidate_redeem_fraction==null?'未记载':v(p.candidate_redeem_fraction*100)}%。剩余 <¥${v(x.tail_cleanup_below_cny)} 则全清；${exitText}月末防僵尸失效且跌破MA20时核验清退。</td></tr>`
    ]):empty('当前策略规格尚未载入。')}
    ${mismatch.map(w=>`<p class="notice"><strong>规格、回测与巡检尚有差异：</strong>${esc(w.message)}。本卡不以网页阶段标签覆盖正式策略证据。</p>`).join('')}
    <p><strong>执行闭环：</strong>每日内核生成建议 → 你在渠道操作 → 夜间采集已受理/待确认流水 → 次日内核对账与去重。网页反馈只是软记录，不干涉内核；当晚采集失败时不能视为已经完成对账。</p>
    <p class="muted">规则来源：${esc(trial.spec_path||'待载入')}；回测：${esc(trial.backtest_report_path||'未绑定')}。本卡直接读取机器规格；规格、正式回测与内核发生冲突时须核对证据。</p>
    <details><summary>查看完整机器规则与研究假设（随规格同步）</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(JSON.stringify({capital:c,rules:r},null,2))}</pre></details>`;
  return collapsiblePanel('rules','📖 6211 试运行使用边界',badge(`v${trial.version||'未载入'}`),body,'当前策略详情与版本 · 规则集中展示');
}

function kernelPanel(){
  const k=kernelJournal.summary||data?.kernel_6211;
  if(!k)return collapsiblePanel('kernel','⚡ 今日操盘指导清单',badge('待导入','warn'),'<p class="muted">尚未导入早盘清单。定时任务完成核心计算并导入 JSON 后，这里将显示结果。</p>','展示早盘任务已导入的清单');
  const acct=k.account||{},dca=k.dca_schedule||{},insts=kernelJournal.actions||[],warns=k.warnings||[],elims=k.stage2_eliminated_candidates||[],run=kernelJournal.run||{};
  const evidencePaused=warns.some(w=>w.code==='satellite_evidence_invalidated'||w.code==='fund_identity_invalidated');
  const bHtml=`${badge(k.window_phase||'', 'good')} ${badge(evidencePaused?'卫星新增暂停':(insts.length?`${insts.length} 项今日操作`:'今日无主动申赎'), evidencePaused?'bad':(insts.length?'warn':'good'))}`;
  const body=`
    ${k.validity_status==='invalidated'?'<p class="notice">此清单因基金身份错误已失效，全部旧操作建议已停用。</p>':''}
    ${run.operation_date&&run.operation_date!==new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())?`<p class="notice">这是 ${esc(run.operation_date)} 的历史清单，今日清单尚未导入，请勿当作今日建议执行。</p>`:''}
    <div class="kernel-provenance">
      <div><small>操盘日期</small><strong>${esc(run.operation_date||k.date||'未知')}</strong></div>
      <div><small>清单生成时间</small><strong>${time(run.generated_at||k.as_of)}</strong></div>
      <div><small>持仓快照时间</small><strong>${time(run.snapshot_as_of||acct.snapshot_as_of)}</strong></div>
      <div><small>计算内核</small><strong>${esc(run.kernel_version||k.kernel_version||'未知')}</strong></div>
    </div>
    <div class="metrics" style="margin:10px 0 14px">
      ${metric('账户有效总资产',`¥ ${money(acct.total_assets_cny)}`,`基金 ¥${money(acct.fund_value_cny)} + 活期宝 ¥${money(acct.effective_wallet_cash_cny)}`)}
      ${metric('本月剩余定投预留',`¥ ${money(acct.reserved_for_remaining_dca_cny)}`,`今日待扣 ¥${money(dca.today_unpaid_cny)} + 后续 ${dca.remaining_trading_days_after_today||0} 个交易日`)}
      ${metric('活期宝可动用机动池',`¥ ${money(acct.discretionary_wallet_cny)}`,`常设缓冲垫 ¥${money(acct.wallet_buffer_target_cny)} · 超垫净结余 ¥${money(acct.excess_above_buffer_cny)}`)}
      ${metric('卫星当月配额与持仓',`${k.monthly_state?.sat_buys_used||0} / ${k.monthly_state?.sat_buys_limit||2} 次`,`持仓及待确认 ${k.monthly_state?.active_sat_positions_count??'—'}/${k.monthly_state?.max_concurrent_sat_positions??3} 只 · 今日拟新增 ${(k.monthly_state?.proposed_new_sat_codes||[]).length} 只；月度次数重置，已有持仓跨月保留`)}
    </div>
    <div class="kernel-section-head"><div><h3>当日建议</h3><p class="muted">按内核输出顺序核对全部建议，再登记实际处理情况。</p></div><span class="kernel-progress">已记录 ${insts.filter(i=>i.status!=='pending').length} / ${insts.length} 项</span></div>
    <div class="kernel-action-list">${insts.length?insts.map((i,index)=>{
      const labels={pending:'待处理',executed:'已反馈执行',partial:'部分执行',skipped:'今日跳过'};
      return `<article class="kernel-action-card" data-kernel-card="${esc(i.action_id)}">
        <div class="kernel-action-main">
          <div class="kernel-action-top"><span class="kernel-step">${String(index+1).padStart(2,'0')}</span>${i.action==='buy'?badge('申购建议','good'):badge('赎回建议','warn')}<span class="kernel-nav-date">信号净值日 ${esc(i.signal_nav_date||'未提供')}</span></div>
          <h3>${esc(i.fund_name)} <small>${esc(i.fund_code)}</small></h3>
          <div class="kernel-action-amount"><small>建议金额</small><strong>¥ ${money(i.recommended_amount_cny)}</strong></div>
          <p class="kernel-funding">${esc(i.funding_source||'资金通道未提供')}</p>
          ${i.buffer_hold_alternative?`<p class="kernel-alternative">${esc(i.buffer_hold_alternative)}</p>`:''}
          <details class="kernel-reason"><summary>查看策略触发依据</summary><p>${esc(i.reason||'未提供')}</p></details>
        </div>
        <div class="kernel-feedback">
          <div class="kernel-feedback-title"><strong>执行反馈</strong><span class="kernel-status ${esc(i.status)}">${esc(labels[i.status]||'待处理')}</span></div>
          <label>处理结果<select data-kernel-status="${esc(i.action_id)}" aria-label="${esc(i.fund_code)} 处理结果">
            ${[['pending','待处理'],['executed','已执行 · 等待渠道核对'],['partial','部分执行'],['skipped','今日跳过']].map(([v,l])=>`<option value="${v}" ${i.status===v?'selected':''}>${l}</option>`).join('')}
          </select></label>
          <label>实际金额 <span>元 · 可选</span><input data-kernel-amount="${esc(i.action_id)}" aria-label="${esc(i.fund_code)} 实际金额" type="number" min="0" max="1000000" step="0.01" placeholder="填写实际操作金额" value="${i.actual_amount_cny??''}"></label>
          <label>备注 <span>可选</span><textarea data-kernel-note="${esc(i.action_id)}" aria-label="${esc(i.fund_code)} 备注" maxlength="500" rows="2" placeholder="例如：限购、暂缓原因">${esc(i.note||'')}</textarea></label>
          <button data-kernel-save="${esc(i.action_id)}">保存反馈</button>
          <small class="kernel-saved-at">${i.feedback_updated_at?`已保存于 ${time(i.feedback_updated_at)}`:'反馈将保存到本机，刷新后仍保留'}</small>
        </div>
      </article>`;
    }).join(''):'<div class="kernel-empty"><strong>今日无主动申赎建议</strong><p>核对渠道核心定投扣款，等待下一次清单更新。</p></div>'}</div>
    <p class="notice kernel-notice">${esc(kernelJournal.notice||'页面反馈只作人工留痕；渠道交易记录和持仓才是确认事实。')}</p>
    ${warns.length?`<div style="margin-top:10px">${warns.map(w=>`<p class="muted">⚠️ ${esc(w.message)}</p>`).join('')}</div>`:''}
    ${elims.length?`<p class="muted" style="margin-top:8px"><strong>同日二阶段门禁过滤：</strong>${elims.map(e=>`${esc(e.fund_code)} ${esc(e.fund_name)} (${esc(e.score)}分 · ${esc(e.filter_reason)})`).join('；')}</p>`:''}
  `;
  return collapsiblePanel('kernel','今日操盘指导清单',bHtml,body,'核对当日建议 · 登记实际执行 · 保留本地记录');
}

function coreDcaDraw(){
  const root=document.querySelector('#core-dca-root');if(!root)return;
  if(strategyView==='plans'){
    root.innerHTML=coreDcaPlanPanel()+tradeReconciliationPanel()+managedAllocationPanel();
  }else if(strategyView==='satellite'){
    root.innerHTML=satelliteCandidatePanel()+`<details class="panel secondary-panel"><summary>研究方向与行业背景</summary>${satelliteFocusPanel()}${satelliteIndustryPanel()}</details>`;
  }else{
    root.innerHTML=kernelPanel()+`<details class="panel secondary-panel"><summary>策略规则与使用边界</summary>${rulesPanel()}</details>`;
  }
}

// Global Event Listeners
document.addEventListener('click', async event => {
  if (page !== 'core_dca') return;

  // Toggle single collapsible panel
  const toggleBtn = event.target.closest('[data-toggle-collapse]');
  if (toggleBtn) {
    const id = toggleBtn.dataset.toggleCollapse;
    collapseState[id] = !collapseState[id];
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Quick navigation pills in toolbar
  const quickToggle = event.target.closest('[data-quick-toggle]');
  if (quickToggle) {
    const id = quickToggle.dataset.quickToggle;
    collapseState[id] = !collapseState[id];
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Expand / collapse all modules
  const expandAllBtn = event.target.closest('[data-expand-all]');
  if (expandAllBtn) {
    const shouldOpen = expandAllBtn.dataset.expandAll === 'true';
    for (const key of Object.keys(collapseState)) {
      if (key !== 'order_log') collapseState[key] = shouldOpen;
    }
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Restore compact view
  const compactBtn = event.target.closest('[data-compact-view]');
  if (compactBtn) {
    collapseState.kernel = true;
    collapseState.alloc = false;
    collapseState.recon = false;
    collapseState.candidates = false;
    collapseState.candidates_all = false;
    collapseState.plans = false;
    collapseState.order_log = false;
    collapseState.focus = false;
    collapseState.industries = false;
    collapseState.rules = true;
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Toggle order log drawer
  const orderLogBtn = event.target.closest('[data-toggle-order-log]');
  if (orderLogBtn) {
    collapseState.order_log = !collapseState.order_log;
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Toggle all candidate routes vs top-5
  const candAllBtn = event.target.closest('[data-toggle-candidates-all]');
  if (candAllBtn) {
    collapseState.candidates_all = !collapseState.candidates_all;
    saveCollapseState();
    coreDcaDraw();
    return;
  }

  // Core DCA Lock / Save actions
  const button = event.target.closest('button');
  if (!button) return;

  if ('kernelSave' in button.dataset) {
    const actionId=button.dataset.kernelSave;
    const status=document.querySelector(`[data-kernel-status="${actionId}"]`)?.value;
    const rawAmount=document.querySelector(`[data-kernel-amount="${actionId}"]`)?.value;
    const note=document.querySelector(`[data-kernel-note="${actionId}"]`)?.value||'';
    button.disabled=true;
    try{
      const response=await fetch('/api/kernel-6211/actions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action_id:actionId,status,actual_amount_cny:rawAmount===''?null:Number(rawAmount),note})});
      const result=await response.json(); if(!response.ok)throw Error(result.error||'保存失败');
      kernelJournal=result; coreDcaDraw(); toast('执行反馈已保存到本机数据库。');
    }catch(error){toast(error.message,'bad');button.disabled=false;}
    return;
  }

  if ('dcaLock' in button.dataset) {
    if (button.dataset.dcaLock === 'true' && JSON.stringify(coreDcaDraft) !== JSON.stringify(coreDcaState.plans)) {
      toast('请先保存修改，再锁定计划', 'bad');
      return;
    }
    button.disabled = true;
    try {
      const response = await fetch('/api/core-dca/lock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision: coreDcaState.revision, locked: button.dataset.dcaLock === 'true' })
      });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || '切换锁定状态失败');
      coreDcaState = result;
      coreDcaDraft = result.plans.map(p => ({ ...p }));
      // If unlocking, ensure plans module is expanded so user can see what to edit
      if (!result.locked) collapseState.plans = true;
      saveCollapseState();
      coreDcaDraw();
      toast(result.locked ? '计划已锁定' : '已解锁，可以编辑');
    } catch (error) {
      toast(error.message, 'bad');
      button.disabled = false;
    }
    return;
  }

  if (coreDcaState?.locked && ('dcaAdd' in button.dataset || 'dcaRemove' in button.dataset || 'dcaSave' in button.dataset)) {
    toast('请先解锁编辑', 'bad');
    return;
  }

  if ('dcaAdd' in button.dataset) {
    const code = data?.funds?.find(f => f.position_bucket === '核心仓')?.code || data?.funds?.[0]?.code;
    if (!code) {
      toast('暂无可选监控基金', 'bad');
      return;
    }
    coreDcaDraft.push({ fund_code: code, cadence: 'monthly', day: 1, amount_cny: '' });
    coreDcaDraw();
  }

  if ('dcaRemove' in button.dataset) {
    coreDcaDraft.splice(Number(button.dataset.dcaRemove), 1);
    coreDcaDraw();
  }

  if ('dcaSave' in button.dataset) {
    button.disabled = true;
    try {
      const plans = coreDcaDraft.map(p => ({ ...p, amount_cny: Number(p.amount_cny) }));
      if (coreDcaDraft.some(p => p.amount_cny === '' || p.amount_cny == null)) throw Error('请填写每次定投金额');
      const response = await fetch('/api/core-dca', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision: coreDcaState.revision, plans })
      });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || '保存失败');
      coreDcaState = result;
      coreDcaDraft = result.plans.map(p => ({ ...p }));
      coreDcaDraw();
      toast('已保存本地计划登记。');
    } catch (error) {
      toast(error.message, 'bad');
    } finally {
      button.disabled = false;
    }
  }
});

document.addEventListener('change', event => {
  if (page !== 'core_dca' || coreDcaState?.locked) return;
  const el = event.target;
  let key = null, index = null;
  for (const name of ['dcaFund', 'dcaCadence', 'dcaDay', 'dcaAmount']) {
    if (name in el.dataset) {
      key = name;
      index = Number(el.dataset[name]);
      break;
    }
  }
  if (key === null || !coreDcaDraft[index]) return;
  const row = coreDcaDraft[index];
  if (key === 'dcaFund') row.fund_code = el.value;
  else if (key === 'dcaCadence') {
    row.cadence = el.value;
    row.day = el.value === 'daily' ? null : 1;
    coreDcaDraw();
  } else if (key === 'dcaDay') row.day = Number(el.value);
  else row.amount_cny = el.value;
});

document.addEventListener('input', event => {
  if (page !== 'core_dca') return;
  if (event.target.id === 'managed-budget-input') {
    managedBudget = Number(event.target.value) || 0;
    coreDcaDraw();
    const input = document.querySelector('#managed-budget-input');
    if (input) input.focus();
    return;
  }
  if (!coreDcaState?.locked && 'dcaAmount' in event.target.dataset) {
    const i = Number(event.target.dataset.dcaAmount);
    if (coreDcaDraft[i]) coreDcaDraft[i].amount_cny = event.target.value;
  }
});
