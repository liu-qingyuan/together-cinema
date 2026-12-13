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
  (root/'bin').mkdir();stub=root/'bin/docker';stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\nif [ "$1" = info ] && [ "${FAKE_DOWN:-}" = 1 ]; then exit 1; fi\nif [ "$1" = context ]; then echo fixture-context; fi\nif [ "$1 $2" = "info --format" ]; then printf "%s\\n" "${FAKE_HOST:-}"; fi\ncase "$*" in *list_jobs*) [ "${FAKE_EXEC_FAIL:-}" = 1 ] && exit 1; printf "%s\\n" "${FAKE_PENDING:-0}"; exit 0;; esac\nif [ "$2" = exec ]; then [ "${FAKE_EXEC_FAIL:-}" = 1 ] && exit 1; printf "%s" "${FAKE_SETUP_CODE:-}"; fi\nexit 0\n');stub.chmod(0o755)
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
 def converter_sandbox(self,memory='384m',cpus='0.25'):
  root,env=self.sandbox();(root/'.env').write_text(f'WATCH_PASSWORD={"a"*64}\nSITE_PASSWORD={"b"*64}\nCONVERTER_MEMORY={memory}\nCONVERTER_CPUS={cpus}\n');(root/'.env').chmod(0o600);return root,env
 def run_converter(self,root,env,*args,stdin=''):return subprocess.run(['sh',str(root/'install.sh'),*args],env=env,input=stdin,capture_output=True,text=True)
 def commands(self,root):return (root/'commands').read_text() if (root/'commands').exists() else ''
 def test_converter_flags_write_both_limits_and_recreate_only_the_converter(self):
  root,env=self.converter_sandbox();env['FAKE_HOST']=f'{8*1024**3} 4'
  p=self.run_converter(root,env,'--converter','--converter-memory','1.5g','--converter-cpus','2');self.assertEqual(p.returncode,0,p.stderr)
  text=(root/'.env').read_text();self.assertIn('CONVERTER_MEMORY=1.5g\n',text);self.assertIn('CONVERTER_CPUS=2\n',text);self.assertIn('WATCH_PASSWORD='+'a'*64,text);self.assertEqual((root/'.env').stat().st_mode&0o777,0o600)
  commands=self.commands(root);self.assertIn('compose up -d --no-deps --force-recreate converter',commands);self.assertNotIn('--build',commands);self.assertNotIn('up --detach',commands)
  self.assertIn('1.5g',p.stdout);self.assertIn('2',p.stdout);self.assertFalse((root/'.install.lock').exists())
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter-cpus','0.5');self.assertEqual(p.returncode,0,p.stderr)
  text=(root/'.env').read_text();self.assertIn('CONVERTER_MEMORY=384m\n',text);self.assertIn('CONVERTER_CPUS=0.5\n',text)
 def test_converter_rejects_invalid_limits_without_changing_env(self):
  for args in [('--converter-memory','64m'),('--converter-memory','abc'),('--converter-memory','1.5'),('--converter-memory','16g'),('--converter-memory','-1g'),
               ('--converter-cpus','0'),('--converter-cpus','-1'),('--converter-cpus','x'),('--converter-cpus','8'),('--converter-memory',)]:
   root,env=self.converter_sandbox();env['FAKE_HOST']=f'{8*1024**3} 4';before=(root/'.env').read_text()
   p=self.run_converter(root,env,'--converter',*args);self.assertNotEqual(p.returncode,0,args);self.assertTrue(p.stderr,args)
   self.assertEqual((root/'.env').read_text(),before,args);self.assertNotIn(' up ',self.commands(root),args)
 def test_converter_without_host_info_still_checks_the_minimum(self):
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter-memory','16g','--converter-cpus','8');self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('CONVERTER_MEMORY=16g',(root/'.env').read_text())
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter-memory','100m');self.assertNotEqual(p.returncode,0);self.assertIn('128m',p.stderr)
 def test_converter_unchanged_values_do_not_recreate(self):
  root,env=self.converter_sandbox(memory='1g',cpus='1');before=(root/'.env').read_text()
  p=self.run_converter(root,env,'--converter','--converter-memory','1g','--converter-cpus','1');self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('unchanged',p.stdout.lower());self.assertEqual((root/'.env').read_text(),before);self.assertNotIn(' up ',self.commands(root));self.assertNotIn('exec',self.commands(root))
 def test_converter_refuses_while_a_conversion_is_queued_or_running(self):
  for fake in [{'FAKE_PENDING':'1'},{'FAKE_EXEC_FAIL':'1'}]:
   root,env=self.converter_sandbox();env.update(fake);before=(root/'.env').read_text()
   p=self.run_converter(root,env,'--converter-memory','1g');self.assertNotEqual(p.returncode,0,fake);self.assertIn('conversion',p.stderr.lower())
   self.assertEqual((root/'.env').read_text(),before);self.assertNotIn(' up ',self.commands(root));self.assertIn('list_jobs',self.commands(root))
 def test_converter_requires_env_and_no_install_options(self):
  root,env=self.sandbox();p=self.run_converter(root,env,'--converter');self.assertNotEqual(p.returncode,0);self.assertIn('./install.sh',p.stderr);self.assertFalse((root/'.env').exists())
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter','--network','--converter-cpus','1');self.assertNotEqual(p.returncode,0);self.assertNotIn(' up ',self.commands(root))
 def test_converter_without_terminal_or_values_fails_clearly(self):
  root,env=self.converter_sandbox();before=(root/'.env').read_text()
  p=subprocess.run(['sh',str(root/'install.sh'),'--converter'],env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=20)
  self.assertNotEqual(p.returncode,0);self.assertIn('--converter-memory',p.stderr);self.assertEqual((root/'.env').read_text(),before);self.assertNotIn(' up ',self.commands(root))
 def test_converter_prompts_keep_current_on_enter_and_ask_again_on_bad_input(self):
  root,env=self.converter_sandbox(memory='512m',cpus='0.5');env['FAKE_HOST']=f'{4*1024**3} 2'
  p=self.run_converter(root,env,'--converter',stdin='\n3\n1\n');self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('Memory limit [512m] (recommended for this machine: 1g (4.0 GiB RAM, 2 CPUs); type "default" to use it)',p.stdout)
  self.assertIn('CPU cores [0.5] (recommended for this machine: 0.5 (4.0 GiB RAM, 2 CPUs))',p.stdout)
  text=(root/'.env').read_text();self.assertIn('CONVERTER_MEMORY=512m\n',text);self.assertIn('CONVERTER_CPUS=1\n',text)
  self.assertIn('compose up -d --no-deps --force-recreate converter',self.commands(root));self.assertIn('2',p.stderr)
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter',stdin='\n\n');self.assertEqual(p.returncode,0,p.stderr);self.assertIn('unchanged',p.stdout.lower());self.assertNotIn(' up ',self.commands(root))
 def test_converter_prompts_show_defaults_and_typing_default_restores_them(self):
  root,env=self.converter_sandbox();p=self.run_converter(root,env,'--converter',stdin='\n\n')
  self.assertIn('Memory limit [384m]',p.stdout);self.assertIn('CPU cores [0.25]',p.stdout);self.assertNotIn('type "default"',p.stdout)
  root,env=self.converter_sandbox(memory='2g',cpus='1.5');p=self.run_converter(root,env,'--converter',stdin='default\ndefault\n');self.assertEqual(p.returncode,0,p.stderr)
  text=(root/'.env').read_text();self.assertIn('CONVERTER_MEMORY=384m\n',text);self.assertIn('CONVERTER_CPUS=0.25\n',text);self.assertIn('type "default"',p.stdout)
  self.assertIn('compose up -d --no-deps --force-recreate converter',self.commands(root))
  root,env=self.converter_sandbox();(root/'.env').write_text(f'WATCH_PASSWORD={"a"*64}\nSITE_PASSWORD={"b"*64}\n');p=self.run_converter(root,env,'--converter',stdin='\n\n');self.assertEqual(p.returncode,0,p.stderr)
  self.assertIn('Memory limit [384m]',p.stdout);self.assertIn('CPU cores [0.25]',p.stdout);self.assertNotIn(' up ',self.commands(root))
 def test_recommended_limits_follow_the_docker_host(self):
  read=lambda root:dict(x.split('=',1) for x in (root/'.env').read_text().splitlines())
  cases=[(f'{1024**3} 1','384m','0.25'),(f'{2*1024**3} 2','512m','0.5'),(f'{16*1024**3} 8','1g','2'),(f'{3*1024**3} 3','768m','0.75'),('','384m','0.25'),('garbage','384m','0.25')]
  for host,memory,cpus in cases:
   root,env=self.sandbox();env['FAKE_HOST']=host;p=self.run_install(root,env,'--check');self.assertEqual(p.returncode,0,p.stderr)
   data=read(root);self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),(memory,cpus),host)
   env['FAKE_HOST']=f'{64*1024**3} 32';self.assertEqual(self.run_install(root,env,'--check').returncode,0);data=read(root)
   self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),(memory,cpus),'rerun must keep '+host)
  root,env=self.sandbox();env['FAKE_DOWN']='1';(root/'.env').write_text(f'WATCH_PASSWORD={"a"*64}\nSITE_PASSWORD={"b"*64}\n');p=self.run_install(root,env,'--check');self.assertEqual(p.returncode,0,p.stderr)
  data=read(root);self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),('384m','0.25'))
  root,env=self.converter_sandbox(memory='2g',cpus='1.5');env['FAKE_HOST']=f'{2*1024**3} 2';p=self.run_converter(root,env,'--converter',stdin='default\ndefault\n');self.assertEqual(p.returncode,0,p.stderr)
  data=read(root);self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),('512m','0.5'))
  root,env=self.converter_sandbox();env['FAKE_HOST']=f'{16*1024**3} 8';p=self.run_converter(root,env,'--converter-memory','default','--converter-cpus','default');self.assertEqual(p.returncode,0,p.stderr)
  data=read(root);self.assertEqual((data['CONVERTER_MEMORY'],data['CONVERTER_CPUS']),('1g','2'))
 def test_help_mentions_converter_and_admin_for_opensubtitles(self):
  p=subprocess.run(['sh',str(ROOT/'install.sh'),'--help'],capture_output=True,text=True);self.assertEqual(p.returncode,0)
  for text in ['--converter','--converter-memory','--converter-cpus','/admin']:self.assertIn(text,p.stdout)
  self.assertIn('OpenSubtitles',p.stdout)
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
  root,env=self.sandbox();p=self.run_install(root,env);self.assertEqual(p.returncode,0,p.stderr);commands=(root/'commands').read_text();self.assertIn('up --build --remove-orphans --detach --wait',commands);self.assertNotIn('prune',commands);self.assertNotIn(' save ',commands);self.assertNotIn('down',commands)
 def test_entry_service_is_on_for_new_and_upgraded_installs_and_switchable(self):
  compose=lambda root:dict(x.split('=',1) for x in (root/'.env').read_text().splitlines()).get('COMPOSE_FILE')
  both,plain='compose.yml:compose.gateway.yml','compose.yml'
  root,env=self.sandbox();p=self.run_install(root,env,'--check');self.assertEqual(p.returncode,0,p.stderr);self.assertEqual(compose(root),both)
  self.assertEqual(self.run_install(root,env,'--check','--no-gateway').returncode,0);self.assertEqual(compose(root),plain)
  self.assertEqual(self.run_install(root,env,'--check').returncode,0);self.assertEqual(compose(root),plain,'a plain choice survives a rerun')
  self.assertEqual(self.run_install(root,env,'--check','--gateway').returncode,0);self.assertEqual(compose(root),both)
  upgraded,env2=self.sandbox();(upgraded/'.env').write_text('WATCH_PASSWORD='+'a'*64+'\nSITE_PASSWORD='+'b'*64+'\n')
  p=self.run_install(upgraded,env2);self.assertEqual(p.returncode,0,p.stderr);self.assertEqual(compose(upgraded),both)
  self.assertIn('ghcr.io',self.run_install(root,env,'--help').stdout)
 def test_converter_mode_refuses_the_entry_service_switch(self):
  root,env=self.converter_sandbox()
  for flag in ['--gateway','--no-gateway']:
   p=self.run_converter(root,env,'--converter',flag);self.assertNotEqual(p.returncode,0);self.assertIn('cannot be combined',p.stderr);self.assertNotIn('up -d',self.commands(root))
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
class ComposeLoggingTests(unittest.TestCase):
 # Needs neither Docker nor a YAML library: a service without a log limit lets json-file logs fill the disk.
 def test_every_service_uses_the_bounded_log_anchor(self):
  lines=(ROOT/'compose.yml').read_text().splitlines()
  start=lines.index('x-logging: &logging')+1
  self.assertEqual(lines[start:start+2],['  driver: json-file',"  options: {max-size: 5m, max-file: '2'}"])
  services,current,body=lines.index('services:'),None,{}
  for line in lines[services+1:]:
   if line and not line.startswith(' '):break
   if line.startswith('  ') and not line.startswith('   ') and line.endswith(':'):current=line.strip()[:-1];body[current]=[]
   elif current:body[current].append(line.strip())
  self.assertEqual(set(body),{'watch','converter','extractor','danmu','https'})
  for name,rows in body.items():
   self.assertIn('logging: *logging',rows,name);self.assertFalse(any(r.startswith('max-size') or r=='driver: json-file' for r in rows),name)
@unittest.skipUnless(shutil.which('docker'),'Compose CLI not installed')
class ComposeShapeTests(unittest.TestCase):
 def test_every_service_log_is_bounded(self):
  import json
  env=os.environ.copy();env.update(WATCH_PASSWORD='fixture-signing-secret-not-for-deployment',SITE_PASSWORD='fixture-site-password-not-for-deployment',DANMU_TOKEN='f'*64)
  for files in ['compose.yml','compose.yml:compose.gateway.yml']:
   p=subprocess.run(['docker','compose','--profile','network','--profile','https','--profile','danmaku','config','--format','json'],cwd=ROOT,env={**env,'COMPOSE_FILE':files},capture_output=True,text=True);self.assertEqual(p.returncode,0,p.stderr)
   for name,service in json.loads(p.stdout)['services'].items():
    self.assertEqual(service['logging'],{'driver':'json-file','options':{'max-size':'5m','max-file':'2'}},(files,name))
 def test_entry_service_overlay_takes_the_port_and_only_reads_data(self):
  import json
  env=os.environ.copy();env.update(WATCH_PASSWORD='fixture-signing-secret-not-for-deployment',SITE_PASSWORD='fixture-site-password-not-for-deployment',HOST_PORT='18123')
  env.pop('GATEWAY_IMAGE',None);env.pop('GATEWAY_PULL_POLICY',None)
  plain=json.loads(subprocess.run(['docker','compose','--profile','https','config','--format','json'],cwd=ROOT,env={**env,'COMPOSE_FILE':'compose.yml'},capture_output=True,text=True,check=True).stdout)['services']
  self.assertNotIn('gateway',plain);self.assertEqual(plain['watch']['ports'][0]['published'],'18123');self.assertNotIn('WATCH_UPSTREAM',plain['https']['environment'])
  s=json.loads(subprocess.run(['docker','compose','--profile','https','config','--format','json'],cwd=ROOT,env={**env,'COMPOSE_FILE':'compose.yml:compose.gateway.yml'},capture_output=True,text=True,check=True).stdout)['services']
  g=s['gateway'];self.assertNotIn('ports',s['watch']);self.assertEqual((g['ports'][0]['host_ip'],g['ports'][0]['published'],g['ports'][0]['target']),('127.0.0.1','18123',8080))
  self.assertEqual(g['image'],'ghcr.io/liu-qingyuan/together-cinema-gateway:latest');self.assertNotIn('build',g);self.assertEqual(g['pull_policy'],'always')
  self.assertEqual({v['target']:v['read_only'] for v in g['volumes']},{'/data':True,'/app/web':True});self.assertTrue(g['read_only']);self.assertEqual(g['cap_drop'],['ALL'])
  self.assertEqual(g['environment'],{'WATCH_PASSWORD':'fixture-signing-secret-not-for-deployment','GATEWAY_UPSTREAM':'watch:8080'})
  self.assertEqual(s['https']['environment']['WATCH_UPSTREAM'],'gateway:8080');self.assertIn('gateway',s['https']['depends_on'])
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
