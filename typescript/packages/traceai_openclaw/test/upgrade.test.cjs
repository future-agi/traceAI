const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {readFileSync} = require('node:fs');
const Module = require('node:module');
const {compatiblePlugin,resolveConfig} = require('@traceai/agent-core');
const {createOpenClawAdapter,parseHost} = require('../dist/adapter.js');
const version=require('../package.json').version;

test('update stages the new owned plugin and requires fresh native consent before replacement',async t=>{
  const home=await fs.mkdtemp(join(tmpdir(),'fi-upgrade-'));
  t.after(()=>fs.rm(home,{recursive:true,force:true}));
  const host=join(home,'.openclaw');await fs.mkdir(host,{mode:0o700});
  const file=join(host,'openclaw.json');
  const original='// keep my comment\n{plugins:{allow:["other","diagnostics-otel","futureagi-openclaw"]},unrelated:{flag:true}}';
  await fs.writeFile(file,original,{mode:0o600});
  const config=await resolveConfig({agent:'openclaw',home,env:{}});
  let lifecycleVersion=version, packageName='@traceai/futureagi-openclaw';
  const commands=[];
  const adapter=createOpenClawAdapter(async args=>{
    commands.push(args);
    if(args[0]==='--version')return 'OpenClaw 2026.10.5';
    assert.equal(args[1],'inspect','headless mode never performs replacement or accepts trust');
    return JSON.stringify({plugin:{enabled:true,status:'loaded',trustedOfficialInstall:true,
      packageName:args[2]==='diagnostics-otel'?'@openclaw/diagnostics-otel':packageName,
      version:args[2]==='diagnostics-otel'?'2026.10.5':lifecycleVersion}});
  });
  const context={config,scope:'user'};
  assert.equal((await adapter.install(context)).registered,true);
  const owned=await fs.readFile(file,'utf8');
  lifecycleVersion='0.0.9';
  assert.equal((await adapter.inspect(context)).registered,false);
  const update=await adapter.install(context);
  assert.equal(update.registered,false);assert.equal(update.trust,'required');
  assert.equal(update.detail,'OPENCLAW_LIFECYCLE_REVIEW_REQUIRED');
  assert.match(update.recovery,/plugins uninstall futureagi-openclaw/);
  assert.match(update.recovery,/plugins install/);
  assert.doesNotMatch(update.recovery,/--force|--accept-capabilities/);
  assert.equal(await fs.readFile(file,'utf8'),owned,'pending consent does not modify host settings');
  const staged=join(config.paths.configDir,'openclaw-lifecycle',version);
  assert.equal(JSON.parse(await fs.readFile(join(staged,'package.json'),'utf8')).version,version);
  lifecycleVersion=version; // native user-approved replacement completed
  assert.equal((await adapter.install(context)).registered,true);
  assert.equal(parseHost(await fs.readFile(file,'utf8')).unrelated.flag,true);
  assert.match(await fs.readFile(file,'utf8'),/keep my comment/);
  packageName='another-package';
  await assert.rejects(adapter.install(context),/LIFECYCLE_REQUIRES_ATTENTION/);
});

test('an installed plugin fits when npm would take it to this release',()=>{
  for(const [installed,current,fits] of [
    ['0.1.0','0.1.0',true],['0.1.0','0.1.7',true],['0.1.8','0.1.7',false],['0.1.9','0.2.0',false],
    ['1.2.3','1.4.0',true],['1.4.1','1.4.0',false],['1.9.9','2.0.0',false],
    ['0.1.1-rc.1','0.1.1-rc.1',true],['0.1.0-rc.1','0.1.1',false],[undefined,'0.1.0',false],['','0.1.0',false],
  ]) assert.equal(compatiblePlugin(installed,current),fits,`${installed} with ${current}`);
});

/** The adapter as the next patch release has it, while OpenClaw still has the plugin of this one. */
function nextRelease(){
  const file=require.resolve('../dist/adapter.js'),loaded=new Module(file,module);
  const next=version.replace(/\d+$/,patch=>Number(patch)+1);
  loaded.filename=file;loaded.paths=module.paths;
  loaded._compile(readFileSync(file,'utf8').replace(`const VERSION = '${version}'`,`const VERSION = '${next}'`),file);
  return {next,create:loaded.exports.createOpenClawAdapter};
}

test('after a package upgrade the plugin of the release before keeps working without a question',async t=>{
  const home=await fs.mkdtemp(join(tmpdir(),'fi-older-'));
  t.after(()=>fs.rm(home,{recursive:true,force:true}));
  const host=join(home,'.openclaw');await fs.mkdir(host,{mode:0o700});
  const file=join(host,'openclaw.json');await fs.writeFile(file,'{}',{mode:0o600});
  const context={config:await resolveConfig({agent:'openclaw',home,env:{}}),scope:'user'};
  let hostVersion='2026.12.24',pluginVersion=version;
  const command=async args=>{
    if(args[0]==='--version')return `OpenClaw ${hostVersion}`;
    assert.equal(args[1],'inspect','nothing is installed or removed');
    const official=args[2]==='diagnostics-otel';
    return JSON.stringify({plugin:{enabled:true,status:'loaded',trustedOfficialInstall:true,
      packageName:official?'@openclaw/diagnostics-otel':'@traceai/futureagi-openclaw',version:official?hostVersion:pluginVersion}});
  };
  assert.equal((await createOpenClawAdapter(command).install(context)).registered,true);
  const {next,create}=nextRelease(),adapter=create(command);
  assert.equal(adapter.version,next);
  for(hostVersion of ['2026.10.5','2026.12.24','2027.1.3','2028.1.1']){
    const state=await adapter.inspect(context);
    assert.equal(state.registered,true);assert.equal(state.trust,'confirmed');
  }
  const again=await adapter.install(context);
  assert.equal(again.registered,true);assert.equal(again.trust,'confirmed','a repeated setup asks nothing');
  const update=await adapter.update(context);
  assert.equal(update.registered,true,'the installed plugin still works while the update waits for consent');
  assert.equal(update.trust,'required');assert.equal(update.detail,'OPENCLAW_LIFECYCLE_REVIEW_REQUIRED');
  assert.match(update.recovery,/plugins uninstall futureagi-openclaw/);
  assert.equal((await adapter.uninstall(context)).registered,false);
  assert.deepEqual({...parseHost(await fs.readFile(file,'utf8'))},{});
  assert.equal((await adapter.install(context)).registered,true);
  pluginVersion='0.0.9';
  assert.equal((await adapter.inspect(context)).registered,false,'another release line needs the update');
});
