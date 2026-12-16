const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict'),path=require('path');
const root=process.argv[2],elements=new Map();
const element=selector=>{if(!elements.has(selector))elements.set(selector,{innerHTML:'',textContent:'',dataset:{},classList:{toggle(){}},setAttribute(){}});return elements.get(selector);};
const context=vm.createContext({document:{querySelector:element,querySelectorAll:()=>[],addEventListener(){},hidden:false},window:{addEventListener(){}},location:{hash:''},localStorage:{getItem(){return null},setItem(){}},console,setTimeout(){},clearTimeout(){},setInterval(){}});
const read=name=>fs.readFileSync(path.join(root,'invest_agent/web/static',name),'utf8');
vm.runInContext(read('backtests.js'),context);
vm.runInContext(read('core-dca.js'),context);
const originalMount=vm.runInContext('coreDcaMount',context);
vm.runInContext(read('app.js').replace('route();load();setInterval(checkForUpdates,VERSION_CHECK_MS);',''),context);
vm.runInContext(`data={funds:[],portfolios:[],trial_6211:{version:'2.3.3'},market_indices:[],strategies:{items:[],registry_valid:true},maintenance:{jobs:[],reports:[]}};coreDcaMount=()=>{};loadIntegrationStatus=()=>{};loadAijijinStatus=()=>{};loadAccessInfo=()=>{};`,context);
vm.runInContext(`data.maintenance.history=[{date:'2026-12-14',run_at:'2026-12-14T08:00:00+08:00',completed_job_count:1,due_job_count:2,status:'abnormal',jobs:[{name:'基金净值',status:'complete',started_at:'2026-12-14T10:15:33+08:00',completed_at:'2026-12-14T10:16:00+08:00',time_source:'job'},{name:'每日持仓快照',status:'failed',started_at:'2026-12-14T08:30:00+08:00',time_source:'legacy_report'}]}]`,context);
const maintenanceHtml=vm.runInContext('updates()',context);
assert.match(maintenanceHtml,/<details class="maintenance-day">\s*<summary>/);
assert.match(maintenanceHtml,/<progress value="1" max="2"/);
for(const label of ['2026-12-14','基金净值','每日持仓快照','开始于 08:00:00','作业完成 <strong>1 / 2','异常','失败']) assert.ok(maintenanceHtml.includes(label));
for(const label of ['开始时间','结束时间','10:15:33','10:16:00','08:30:00']) assert.ok(!maintenanceHtml.includes(label));
for(const [hash,page,viewKey,view] of [
 ['holdings','funds','fundsView','holdings'],['funds','funds','fundsView','watch'],
 ['strategies','core_dca','strategyView','library'],['core_dca','core_dca','strategyView','today'],
 ['dca_plans','core_dca','strategyView','plans'],['satellite','core_dca','strategyView','satellite'],
 ['updates','system','systemView','jobs'],['integrations','system','systemView','integrations'],
 ['access','system','systemView','access']]){
 context.location.hash='#'+hash;vm.runInContext('route()',context);
 assert.equal(vm.runInContext('page',context),page);assert.equal(vm.runInContext(viewKey,context),view);
 assert.ok(element('#content').innerHTML.includes('workspace-tabs'));
}
context.location.hash='#overview';vm.runInContext('route()',context);
assert.equal((element('#content').innerHTML.match(/data-distribution=/g)||[]).length,3);
assert.ok(!element('#content').innerHTML.includes('未登记实盘执行策略'));
vm.runInContext(`kernelPanel=()=> 'CURRENT';rulesPanel=()=> 'RULES';coreDcaPlanPanel=()=> 'PLANS';tradeReconciliationPanel=()=> 'RECON';managedAllocationPanel=()=> 'ALLOCATION';satelliteCandidatePanel=()=> 'CANDIDATES';satelliteFocusPanel=()=> 'FOCUS';satelliteIndustryPanel=()=> 'INDUSTRIES';strategyView='today';coreDcaDraw();`,context);
assert.ok(element('#core-dca-root').innerHTML.includes('CURRENT'));
assert.ok(!element('#core-dca-root').innerHTML.includes('PLANS'));
vm.runInContext(`strategyView='plans';coreDcaDraw();`,context);
assert.ok(element('#core-dca-root').innerHTML.includes('PLANS'));
assert.ok(!element('#core-dca-root').innerHTML.includes('CURRENT'));
vm.runInContext(`strategyView='satellite';coreDcaDraw();`,context);
assert.ok(element('#core-dca-root').innerHTML.includes('CANDIDATES'));
assert.ok(!element('#core-dca-root').innerHTML.includes('CURRENT'));
const html=read('index.html');assert.equal((html.match(/data-page=/g)||[]).length,5);
console.log('Navigation aliases, isolated workspace panels, five primary entries, distribution switch: OK');

(async()=>{
  let fetches=0;
  context.fetch=async url=>{fetches++;return {ok:true,json:async()=>url.includes('actions')?{run:{operation_date:'fixture-current'},actions:[]}:{plans:[{amount_cny:10}],locked:false}};};
  vm.runInContext("coreDcaState={plans:[],locked:false};coreDcaDraft=[{amount_cny:99}];coreDcaEvidenceRevision='old';dataRevision='new';strategyView='today';",context);
  await originalMount();
  assert.equal(fetches,2);assert.equal(vm.runInContext('coreDcaDraft[0].amount_cny',context),99);
  assert.equal(vm.runInContext('kernelJournal.run.operation_date',context),'fixture-current');
  await originalMount();assert.equal(fetches,2);
  console.log('Changed data refreshes evidence once and preserves an unlocked draft: OK');
})().catch(error=>{console.error(error);process.exitCode=1});
