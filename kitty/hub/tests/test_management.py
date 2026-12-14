"""Local ownership, stale selections, and rollback when editing native configurations."""
from contextlib import redirect_stdout
import fcntl
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import catalog as cat
import connections as c
import management as mg
import service_ops as ops
import services_catalog as svc
import software_catalog as sw
import sources


class ManagementTest(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        env={k:str(self.root/v) for k,v in [('HOME','home'),('XDG_CONFIG_HOME','conf'),('XDG_DATA_HOME','data'),
                                             ('XDG_STATE_HOME','state'),('XDG_CONFIG_DIRS','etc'),('XDG_RUNTIME_DIR','run')]}
        for path in env.values(): Path(path).mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ,env))

    def test_filezilla_edit_preserves_other_native_content_and_checks_version(self):
        path=c.site_store()
        xml='<FileZilla3><Servers><!--keep--><Folder>Lab<Server><Host>example</Host><Protocol>1</Protocol><Name>A/B</Name></Server></Folder><Server><Protocol>0</Protocol><Pass encoding="base64">test-only</Pass><Name>Other</Name></Server></Servers></FileZilla3>'
        cat.write_atomic(path,xml)
        nested=c.filezilla_sites()[0]
        saved=c.add_site('传输站',c.parse_address('sftp://user@host:2222/data/子目录','sftp'))
        data=ET.parse(path)
        self.assertEqual(data.findtext(".//Server[Name='传输站']/RemoteDir"),'1 0 4 data 3 子目录')
        self.assertEqual(data.findtext(".//Server[Name='传输站']/Logontype"),'2')
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError): c.delete_site(nested,nested.meta['version'])
        with self.assertRaises(ValueError): c.add_site('传输站',c.parse_address('host','sftp'))
        mg.remove_local('sftp',saved,mg.prepare('sftp',saved))
        current=c.filezilla_sites()[0]
        mg.remove_local('sftp',current,mg.prepare('sftp',current))
        self.assertEqual(c.filezilla_sites(),[])
        self.assertIn('<!--keep-->',path.read_text())
        self.assertEqual(ET.parse(path).findtext('.//Pass'),'test-only')
        self.assertEqual(ET.parse(path).find('.//Folder').text,'Lab')

    def test_native_filezilla_editor_lock(self):
        folder=c.site_store().parent
        folder.mkdir(parents=True)
        # A separate process must own the POSIX record lock.
        with (folder/'lockfile').open('a+b') as lock:
            fcntl.lockf(lock,fcntl.LOCK_EX,1,3)
            probe=subprocess.run([sys.executable,'-c',
                "import connections as c; c.add_site('busy',c.parse_address('host','sftp'))"],
                cwd=Path(c.__file__).parent,capture_output=True,text=True)
            self.assertNotEqual(probe.returncode,0)
            self.assertIn('正在编辑',probe.stderr)
            self.assertFalse(c.site_store().exists())

    def test_profile_named_deletion_link_and_stale_file(self):
        ep=c.parse_address('vnc://example:5902','desktop')
        path=c.save_desktop_profile(ep,name='我的桌面')
        with self.assertRaises(ValueError): c.save_desktop_profile(ep,name='我的桌面')
        row=c.desktop_item(path)
        plan=mg.prepare('desktop',row)
        path.write_text(path.read_text()+'quality=1\n')
        with self.assertRaises(ValueError): mg.remove_local('desktop',row,plan)
        link=path.with_name('link.remmina')
        link.symlink_to(path)
        linked=c.desktop_item(link)
        mg.remove_local('desktop',linked,mg.prepare('desktop',linked))
        self.assertTrue(path.is_file()); self.assertFalse(os.path.lexists(link))
        row=c.desktop_item(path)
        mg.remove_local('desktop',row,mg.prepare('desktop',row))
        self.assertFalse(path.exists())
        self.assertEqual(c.inventory('desktop')[0],[])

    def test_ssh_shared_include_preserves_others_and_stale_changes(self):
        folder=Path.home()/'.ssh'
        extra=folder/'hosts.conf'
        main=folder/'config'
        original=f'Include "{extra}"\nHost primary\n  HostName one.example\nMatch all\n  ServerAliveInterval 43\n'
        cat.write_atomic(main,original)
        cat.write_atomic(extra,'# shared\nHost "old" friend # retain\n  HostName same.example\nHost old\n  Port 2222\nHost other\n  User visitor\n')
        def resolved(alias):
            return subprocess.check_output(['ssh','-G','-F',str(main),'--',alias],stderr=subprocess.DEVNULL,text=True)
        before=resolved('friend')
        host=sources.add_alias('new-lab',c.parse_address('alice@new.example:2244','sftp'))
        self.assertEqual(resolved('friend'),before)
        self.assertIn('hostname new.example\n',resolved(host.target))
        self.assertIn('port 2244\n',resolved(host.target))
        with self.assertRaises(ValueError): sources.add_alias('NEW-lab',c.parse_address('other','sftp'))
        sources.remember(sources.Host('old'))
        sources.remember(sources.Host('bob@OLD',2222))
        c.remember('sftp',c.parse_address('bob@old:2222/files','sftp'))
        row=next(i for i in c.inventory('sftp')[0] if i.meta.get('host')==sources.Host('old'))
        plan=mg.prepare('sftp',row)
        extra.write_text(extra.read_text()+'# change\n')
        with self.assertRaises(ValueError): mg.remove_local('sftp',row,plan)
        mg.remove_local('sftp',row,mg.prepare('sftp',row))
        self.assertTrue('# retain' in extra.read_text() and '# change' in extra.read_text())
        self.assertEqual(resolved('friend'),before)
        self.assertNotIn('Port 2222',extra.read_text())
        self.assertNotIn('old',[h.target for h,_ in sources.all_hosts()])
        self.assertNotIn('old',[i.name for i in c.inventory('sftp')[0]])
        self.assertFalse(any('old' in i.name.casefold() for i in c.inventory('sftp')[0]))
        self.assertIn('Match all',main.read_text())

    def test_personal_launchers_and_existing_path_registration(self):
        launcher=ops.desktop_file('launcher','demo','演示软件','/usr/bin/true "a b" "100%"')
        subprocess.run(['desktop-file-validate',str(launcher)],check=True)
        with self.assertRaises(FileExistsError): ops.desktop_file('launcher','demo','重复','true')
        row=sw.local_file(launcher,'个人启动器')
        cat.preference('software_paths',str(launcher))
        row.meta['registered']=True
        plan=mg.prepare('software',row)
        with patch.object(cat,'trash',side_effect=ValueError('failed')),self.assertRaises(ValueError):
            mg.remove_local('software',row,plan)
        self.assertIn(str(launcher),cat.prefs()['software_paths'])
        mg.remove_local('software',row,plan)
        self.assertFalse(launcher.exists())
        self.assertNotIn(str(launcher),cat.prefs()['software_paths'])
        login=ops.desktop_file('login','demo','演示登录','true')
        row=next(r for r in svc.login_entries() if r.path==login)
        mg.remove_local('services',row,mg.prepare('services',row))
        self.assertFalse(login.exists())
        project=Path.home()/'source'; project.mkdir()
        cat.preference('software_paths',str(project))
        row=sw.local_file(project,'手动登记')
        row.meta['registered']=True
        mg.remove_local('software',row,mg.prepare('software',row))
        self.assertTrue(project.is_dir())
        self.assertEqual(cat.prefs()['software_paths'],[])
        row=cat.Item('apt:example','example','APT 手动',meta={'kind':'apt','name':'example'})
        self.assertEqual(mg.prepare('software',row).token,('sudo','apt-get','remove','--','example'))
        self.assertEqual(mg.install_command('apt','example'),['sudo','apt-get','install','--','example'])
        with self.assertRaises(ValueError): mg.install_command('apt','--some-option')

    def test_unit_archive_rolls_back_and_preserves_enablement(self):
        folder=ops.local_dirs(True)[0]
        name='workbench-test.service'
        path=folder/name
        cat.write_atomic(path,'[Unit]\nDescription=test\n')
        link=folder/'default.target.wants'/name
        link.parent.mkdir()
        link.symlink_to(path)
        row=cat.Item('user:'+name,name,'用户 systemd',path=path,meta={'kind':'unit','user':True,'state':'enabled','active':'active'})
        self.enterContext(patch.object(svc,'unit_list',return_value=[row]))
        self.enterContext(patch.object(svc,'unit_dirs',return_value=[folder]))
        plan=ops.unit_plan(row)
        self.assertEqual(set(plan['files']),{str(link),str(path)})
        self.assertEqual(plan['stop'],[name])
        calls=[]
        def fail_once(user,*args):
            calls.append(args)
            if args==('daemon-reload',) and calls.count(args)==1: raise ValueError('reload failed')
        with patch.object(ops,'control',side_effect=fail_once),self.assertRaises(ValueError): ops.retire_unit(plan)
        self.assertTrue(path.is_file()); self.assertTrue(link.is_symlink())
        self.assertIn(('start','--',name),calls)
        with patch.object(ops,'control'),redirect_stdout(StringIO()):
            archives=ops.retire_unit(ops.unit_plan(row))
        self.assertFalse(path.exists()); self.assertFalse(os.path.lexists(link))
        self.assertTrue(any((Path(a)/name).is_file() for a in archives))

    def test_manual_system_install_backed_up_in_selected_directory(self):
        folder=self.root/'opt'; folder.mkdir()
        app=folder/'test-app'; app.mkdir()
        (app/'test-file').touch()
        self.enterContext(patch.object(ops,'SYSTEM_INSTALL_DIRS',(folder,)))
        row=sw.local_file(app,'安装目录')
        plan=mg.prepare('software',row)
        self.assertEqual(plan.kind,'system-software')
        def native(args,admin):
            self.assertTrue(admin)
            subprocess.run(list(map(str,args)),check=True)
        with patch.object(ops,'native',side_effect=native),redirect_stdout(StringIO()):
            ops.retire_install(str(app),plan.token)
        self.assertFalse(app.exists())
        self.assertEqual(len(list((folder/'.kitty-hub-deleted').glob('*/test-app/test-file'))),1)

    def test_packaged_unit_with_local_override_and_template_instance(self):
        local=ops.local_dirs(True)[0]
        vendor=self.root/'vendor'; vendor.mkdir()
        self.enterContext(patch.object(svc,'unit_dirs',return_value=[local,vendor]))
        packed=vendor/'package.service'
        cat.write_atomic(packed,'[Unit]\n')
        row=cat.Item('u','package.service','',path=packed,meta={'kind':'unit','user':True,'state':'enabled','active':'active'})
        with self.assertRaises(ValueError): ops.unit_plan(row)
        drop=local/'package.service.d/custom.conf'
        cat.write_atomic(drop,'[Service]\n')
        plan=ops.unit_plan(row)
        self.assertEqual(plan['kind'],'override'); self.assertEqual(list(plan['files']),[str(drop)])
        self.assertEqual(plan['stop'],[])
        template=local/'job@.service'
        cat.write_atomic(template,'[Unit]\n')
        target=local/'default.target.wants'
        target.mkdir()
        for who in ('a','b'): (target/f'job@{who}.service').symlink_to(template)
        row=cat.Item('u','job@a.service','',path=template,meta={'kind':'unit','user':True,'state':'enabled','active':'active'})
        plan=ops.unit_plan(row)
        self.assertEqual(plan['kind'],'instance')
        self.assertEqual(list(plan['files']),[str(target/'job@a.service')])
        self.assertEqual(plan['stop'],['job@a.service'])
        override=local/'job@a.service.d/override.conf'
        cat.write_atomic(override,'[Service]\n')
        self.assertEqual(set(ops.unit_plan(row)['files']),{str(target/'job@a.service'),str(override)})
        explicit=local/'job@b.service'
        cat.write_atomic(explicit,'[Unit]\n')
        (target/'job@b.service').unlink()
        (target/'job@b.service').symlink_to(explicit)
        other=cat.Item('v',explicit.name,'',path=explicit,meta=row.meta.copy())
        base=cat.Item('t',template.name,'',path=template,meta={'kind':'unit','user':True,'state':'disabled','active':'inactive'})
        with patch.object(svc,'unit_list',return_value=[base,row,other]):
            plan=ops.unit_plan(base)
        self.assertEqual(plan['stop'],['job@a.service'])
        self.assertNotIn(str(target/'job@b.service'),plan['files'])
