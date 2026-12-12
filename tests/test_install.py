import os,shutil,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class InstallerTests(unittest.TestCase):
 def test_help_is_usable_without_docker_or_secret_creation(self):
  p=subprocess.run(['sh',str(ROOT/'install.sh'),'--help'],capture_output=True,text=True)
  self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('--network',p.stdout)
 def sandbox(self):
  temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);root=Path(temp.name)
  for n in ['install.sh','uninstall.sh']:shutil.copy2(ROOT/n,root/n)
  (root/'bin').mkdir();stub=root/'bin/docker';stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\nif [ "$1" = info ] && [ "${FAKE_DOWN:-}" = 1 ]; then exit 1; fi\nif [ "$1" = context ]; then echo fixture-context; fi\nif [ "$2" = exec ]; then [ "${FAKE_EXEC_FAIL:-}" = 1 ] && exit 1; printf "%s" "${FAKE_SETUP_CODE:-}"; fi\nexit 0\n');stub.chmod(0o755)
  env=os.environ.copy();env['PATH']=str(root/'bin')+os.pathsep+env['PATH'];env['DOCKER_LOG']=str(root/'commands');return root,env
 def run_install(self,root,env,*args):return subprocess.run(['sh',str(root/'install.sh'),*args],env=env,capture_output=True,text=True)
 def test_check_generates_private_unique_secrets_without_starting(self):
  root,env=self.sandbox();p=self.run_install(root,env,'--check');self.assertEqual(p.returncode,0,p.stderr);data=dict(x.split('=',1) for x in (root/'.env').read_text().splitlines());self.assertEqual(len(data['WATCH_PASSWORD']),64);self.assertNotEqual(data['WATCH_PASSWORD'],data['SITE_PASSWORD']);self.assertEqual((root/'.env').stat().st_mode&0o777,0o600);self.assertNotIn(' up ',(root/'commands').read_text());self.assertNotIn(data['WATCH_PASSWORD'],p.stdout+p.stderr)
 def test_repeat_preserves_secret_and_merges_profiles(self):
  root,env=self.sandbox();self.assertEqual(self.run_install(root,env,'--check').returncode,0);old=(root/'.env').read_text().splitlines()[0];p=self.run_install(root,env,'--check','--network','--domain','cinema.example.com','--port','18080');self.assertEqual(p.returncode,0,p.stderr);text=(root/'.env').read_text();self.assertEqual(text.splitlines()[0],old);self.assertIn('COMPOSE_PROFILES=network,https',text);self.assertIn('COOKIE_SECURE=true',text);self.assertIn('HOST_PORT=18080',text);self.assertFalse((root/'.install.lock').exists())
 def test_converter_resources_are_added_when_missing_and_kept_when_set(self):
  read=lambda root:dict(x.split('=',1) for x in (root/'.env').read_text().splitlines())
  root,env=self.sandbox();self.assertEqual(self.run_install(root,env,'--check').returncode,0);data=read(root)
  self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),('384m','0.25'))
  secret='a'*64;(root/'.env').write_text(f'WATCH_PASSWORD={secret}\nSITE_PASSWORD={"b"*64}\n');self.assertEqual(self.run_install(root,env,'--check').returncode,0);data=read(root)
  self.assertEqual((data['WATCH_PASSWORD'],data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),(secret,'384m','0.25'))
  (root/'.env').write_text(f'WATCH_PASSWORD={secret}\nSITE_PASSWORD={"b"*64}\nCONVERTER_MEMORY=1g\nCONVERTER_CPUS=1.5\n');p=self.run_install(root,env,'--check');self.assertEqual(p.returncode,0,p.stderr);data=read(root)
  self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),('1g','1.5'))
 def test_danmaku_writes_token_and_internal_url_once_only_when_enabled(self):
  lines=lambda root:(root/'.env').read_text().splitlines()
  read=lambda root:dict(x.split('=',1) for x in lines(root))
  root,env=self.sandbox();self.assertEqual(self.run_install(root,env,'--check').returncode,0)
  self.assertFalse({'DANMU_TOKEN','WATCH_DANMU_API_URL'}&set(read(root)));self.assertNotIn('danmaku',read(root)['COMPOSE_PROFILES'])
  fresh,env2=self.sandbox();existing,env3=self.sandbox();(existing/'.env').write_text('WATCH_PASSWORD='+'a'*64+'\nSITE_PASSWORD='+'b'*64+'\nCOMPOSE_PROFILES=network\nDANMU_TOKEN=\nWATCH_DANMU_API_URL=\n')
  tokens=[]
  for root,env in [(fresh,env2),(existing,env3)]:
   p=self.run_install(root,env,'--check','--danmaku');self.assertEqual(p.returncode,0,p.stderr);data=read(root);token=data['DANMU_TOKEN']
   self.assertRegex(token,'^[0-9a-f]{64}$');self.assertEqual(data['WATCH_DANMU_API_URL'],'http://danmu:9321/'+token);self.assertIn('danmaku',data['COMPOSE_PROFILES'].split(','));self.assertNotIn(token,p.stdout+p.stderr)
   self.assertEqual((root/'.env').stat().st_mode&0o777,0o600);tokens.append(token)
   before=lines(root);self.assertEqual(self.run_install(root,env,'--check','--danmaku').returncode,0);self.assertEqual(lines(root),before)
  self.assertEqual(read(existing)['COMPOSE_PROFILES'],'network,danmaku');self.assertNotEqual(tokens[0],tokens[1])
 def test_install_waits_and_preserves_data_no_backup_or_prune(self):
  root,env=self.sandbox();p=self.run_install(root,env);self.assertEqual(p.returncode,0,p.stderr);commands=(root/'commands').read_text();self.assertIn('up --build --detach --wait',commands);self.assertNotIn('prune',commands);self.assertNotIn(' save ',commands);self.assertNotIn('down',commands)
 def test_install_ends_with_the_site_settings_address_and_an_unclaimed_setup_code(self):
  root,env=self.sandbox();env['FAKE_SETUP_CODE']='ABCD-EFGH-JKLM';p=self.run_install(root,env);self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('http://127.0.0.1:8080/admin',p.stdout);self.assertIn('ABCD-EFGH-JKLM',p.stdout)
  self.assertIn('compose exec -T watch python -m cinema.site_settings',(root/'commands').read_text())
  env['FAKE_SETUP_CODE']='';p=self.run_install(root,env,'--domain','cinema.example.com');self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('https://cinema.example.com/admin',p.stdout);self.assertNotIn('ABCD-EFGH-JKLM',p.stdout);self.assertNotIn('Setup code',p.stdout)
 def test_setup_code_lookup_failure_does_not_fail_a_healthy_install(self):
  root,env=self.sandbox();env['FAKE_EXEC_FAIL']='1';p=self.run_install(root,env);self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('http://127.0.0.1:8080/admin',p.stdout);self.assertIn('docker compose logs watch',p.stdout);self.assertNotIn('Setup code (one-time',p.stdout)
 def test_bad_domain_port_or_unknown_flags_have_no_side_effect(self):
  for args in [('--domain','bad.example;touch pwn'),('--domain','https://example.com'),('--port','70000'),('--port','abc'),('--unknown',)]:
   root,env=self.sandbox();p=self.run_install(root,env,*args);self.assertNotEqual(p.returncode,0);self.assertFalse((root/'.env').exists());self.assertFalse((root/'commands').exists())
 def test_no_daemon_no_env_creation(self):
  root,env=self.sandbox();env['FAKE_DOWN']='1';p=self.run_install(root,env);self.assertNotEqual(p.returncode,0);self.assertFalse((root/'.env').exists())
 def test_existing_placeholder_is_not_accepted(self):
  root,env=self.sandbox();(root/'.env').write_text('WATCH_PASSWORD=CHANGE_ME_TO_AT_LEAST_32_RANDOM_CHARACTERS\nSITE_PASSWORD=CHANGE_ME_TO_A_DIFFERENT_RANDOM_SECRET\n');p=self.run_install(root,env,'--check');self.assertNotEqual(p.returncode,0)
 def test_uninstall_requires_explicit_data_purge(self):
  root,env=self.sandbox()
  for args,expected in [((),0),(('--purge-data',),64),(('--purge-data','--yes'),0)]:
   log=root/'commands';log.unlink(missing_ok=True);p=subprocess.run(['sh',str(root/'uninstall.sh'),*args],env=env,capture_output=True,text=True);self.assertEqual(p.returncode,expected)
   if expected==64:self.assertFalse(log.exists())
   elif not args:self.assertNotIn('--volumes',log.read_text())
   else:self.assertIn('--volumes',log.read_text())
class BuildContextTests(unittest.TestCase):
 def test_every_context_copy_source_is_allowed_by_dockerignore(self):
  allowed=[x[1:].rstrip('/') for x in (ROOT/'.dockerignore').read_text().splitlines() if x.startswith('!')]
  for name in ['Dockerfile','extractor.Dockerfile']:
   for line in (ROOT/name).read_text().splitlines():
    words=line.split()
    if not words or words[0].upper()!='COPY' or any(w.startswith('--from') for w in words):continue
    for src in [w for w in words[1:-1] if not w.startswith('--')]:
     src=src.removeprefix('./').rstrip('/');self.assertTrue(any(src==a or src.startswith(a+'/') for a in allowed),f'{name} copies {src} but .dockerignore does not allow it')
@unittest.skipUnless(shutil.which('docker'),'Compose CLI not installed')
class ComposeShapeTests(unittest.TestCase):
 def test_tmpfs_options_are_one_mount_not_yaml_flow_items(self):
  import json
  env=os.environ.copy();env['WATCH_PASSWORD']='fixture-signing-secret-not-for-deployment';env['SITE_PASSWORD']='fixture-site-password-not-for-deployment'
  p=subprocess.run(['docker','compose','--profile','network','--profile','https','config','--format','json'],cwd=ROOT,env=env,capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr);data=json.loads(p.stdout)
  for service in ['watch','converter','extractor','https']:
   mounts=data['services'][service]['tmpfs'];self.assertEqual(len(mounts),1,(service,mounts));self.assertTrue(mounts[0].startswith('/tmp:'));self.assertIn('mode=',mounts[0])
 def test_core_shared_image_has_one_build_owner(self):
  import json
  env=os.environ.copy();env['WATCH_PASSWORD']='fixture-signing-secret-not-for-deployment';env['SITE_PASSWORD']='fixture-site-password-not-for-deployment'
  p=subprocess.run(['docker','compose','config','--format','json'],cwd=ROOT,env=env,capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr);s=json.loads(p.stdout)['services'];self.assertIn('build',s['watch']);self.assertNotIn('build',s['converter']);self.assertEqual(s['watch']['image'],s['converter']['image']);self.assertEqual(s['converter']['pull_policy'],'never')
 def test_danmaku_profile_is_internal_pinned_and_bounded(self):
  import json
  base=os.environ.copy();base.update(WATCH_PASSWORD='fixture-signing-secret-not-for-deployment',SITE_PASSWORD='fixture-site-password-not-for-deployment')
  for key in ['DANMU_TOKEN','WATCH_DANMU_API_URL','COMPOSE_PROFILES']:base.pop(key,None)
  p=subprocess.run(['docker','compose','config','--format','json'],cwd=ROOT,env=base,capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr);s=json.loads(p.stdout)['services']
  self.assertNotIn('danmu',s);self.assertEqual(s['watch']['environment']['WATCH_DANMU_API_URL'],'')
  env={**base,'DANMU_TOKEN':'f'*64,'WATCH_DANMU_API_URL':'http://danmu:9321/'+'f'*64}
  p=subprocess.run(['docker','compose','--profile','danmaku','config','--format','json'],cwd=ROOT,env=env,capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr);s=json.loads(p.stdout)['services'];d=s['danmu']
  self.assertEqual(s['watch']['environment']['WATCH_DANMU_API_URL'],'http://danmu:9321/'+'f'*64)
  self.assertEqual(d['image'],'logvar/danmu-api:1.22.2@sha256:4d91e22f4a41fb505e7f333fe1c7509262e99b8509440f98017c170f08c5f7fd');self.assertNotIn('ports',d)
  e=d['environment'];self.assertEqual((e['TOKEN'],e['RATE_LIMIT_MAX_REQUESTS'],e['LIKE_SWITCH'],e['GROUP_MINUTE']),('f'*64,'0','false','0'));self.assertTrue(e['SOURCE_ORDER'])
  for bad in ['renren','hanjutv','dandan']:self.assertNotIn(bad,e['SOURCE_ORDER'].split(','))
  self.assertEqual((int(d['mem_limit']),int(d['memswap_limit'])),(384*1024**2,384*1024**2))
 def test_converter_resources_default_and_follow_env(self):
  import json
  for extra,memory,cpus in [({},384*1024**2,0.25),({'CONVERTER_MEMORY':'1g','CONVERTER_CPUS':'1.5'},1024**3,1.5)]:
   env=os.environ.copy();env.pop('CONVERTER_MEMORY',None);env.pop('CONVERTER_CPUS',None);env.update(extra);env['WATCH_PASSWORD']='fixture-signing-secret-not-for-deployment';env['SITE_PASSWORD']='fixture-site-password-not-for-deployment'
   p=subprocess.run(['docker','compose','config','--format','json'],cwd=ROOT,env=env,capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr);c=json.loads(p.stdout)['services']['converter']
   self.assertEqual(int(c['mem_limit']),memory);self.assertEqual(float(c['cpus']),cpus)
   w=json.loads(p.stdout)['services']['watch']['environment'];self.assertEqual((w['CONVERTER_MEMORY'],w['CONVERTER_CPUS']),(extra.get('CONVERTER_MEMORY','384m'),extra.get('CONVERTER_CPUS','0.25')))
