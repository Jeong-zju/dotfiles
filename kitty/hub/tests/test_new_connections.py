"""Exercise the creation and quick-connect forms with fresh SSH configurations."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import connections as c
import kitty_hub
import sources
import sftp_open


class NewConnectionsTest(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools=self.root/'bin'
        tools.mkdir()
        ssh=tools/'ssh'
        ssh.write_text('#!/bin/sh\nexec /usr/bin/ssh -F "$HOME/.ssh/config" "$@"\n')
        ssh.chmod(0o700)
        self.enterContext(patch.dict(os.environ,{'HOME':str(self.root),'XDG_CONFIG_HOME':str(self.root/'conf'),
            'XDG_DATA_HOME':str(self.root/'data'),'XDG_STATE_HOME':str(self.root/'state'),
            'PATH':str(tools)+':'+os.environ['PATH']}))
        self.config=self.root/'.ssh/config'
        self.included=self.root/'.ssh/hosts'
        c.cat.write_atomic(self.config,'Include "'+str(self.included)+'"\n')
        c.cat.write_atomic(self.included,'Host team-a\n  HostName 192.0.2.53\n  User visitor\n  Port 2253\n')

    def form(self,kind,name,address):
        hub=kitty_hub.Hub.__new__(kitty_hub.Hub)
        hub.mode='desktop' if kind=='ssh-desktop' else 'sftp'
        hub.connection_changed=Mock()
        hub.start_form(kind)
        hub.submit('new-value',name)
        hub.submit('new-value',address)
        return hub.connection_changed.call_args.args[0]

    def test_new_forms_use_the_same_destination_as_fast_connect(self):
        ep=c.Endpoint('ssh','192.0.2.63','lab',2263)
        self.form('ssh-desktop','仪器 甲',ep.uri)
        self.assertEqual(self.form('ssh-desktop','备用入口','仪器 甲').meta['endpoint'],ep)
        alias=self.form('alias','desk-alias','仪器 甲').meta['host']
        route=sources.ssh_settings(alias)
        self.assertEqual((route['hostname'],route['user'],route['port']),('192.0.2.63','lab','2263'))
        site=self.form('site','文件传输','仪器 甲:/a #100%/b?')
        native=ElementTree.parse(c.site_store()).find('.//Server')
        self.assertEqual(c.client_command('sftp',site),['filezilla','--site','0/文件传输'])
        self.assertEqual([native.findtext(k) for k in ('Host','User','Port','RemoteDir')],
                         ['192.0.2.63','lab','2263','1 0 7 a #100% 2 b?'])
        hub=kitty_hub.Hub.__new__(kitty_hub.Hub);hub.connect=Mock()
        hub.submit('host','other@仪器 甲:2200')
        hub.connect.assert_called_once_with(sources.Host('other@192.0.2.63',2200))
        self.assertEqual(c.quick_desktop('仪器 甲').meta['endpoint'],ep)
        self.assertEqual(c.quick_desktop('guide@仪器 甲:2231').meta['endpoint'],c.Endpoint('ssh','192.0.2.63','guide',2231))
        self.assertEqual(c.quick_desktop('plain.invalid:3391').meta['endpoint'].scheme,'rdp')
        self.assertEqual(c.quick_desktop('vnc://plain.invalid:5902',repair=True).meta['endpoint'].port,5902)
        self.assertEqual(c.ssh_address('ssh -p 2244 guide@desk-alias').ssh_host(),sources.Host('guide@desk-alias',2244))

    def test_true_alias_clone_keeps_native_routing_and_keys(self):
        self.included.write_text(self.included.read_text()+'  ProxyJump gateway\n  IdentityFile /demo/team-key\n  IdentitiesOnly yes\n')
        before=sources.ssh_settings(sources.Host('team-a'))
        self.form('alias','second-name','other@team-a:2501')
        clone=sources.ssh_settings(sources.Host('second-name'))
        self.assertEqual(clone,dict(before,user='other',port='2501'))
        self.assertEqual(sources.ssh_settings(sources.Host('team-a')),before)
        ep=c.ssh_address('team-a:/data',directory=True)
        self.assertEqual(ep.terminal_command(),['sftp','--','team-a:/data/'])
        with self.assertRaisesRegex(ValueError,'跳板'): self.form('site','jump-site','team-a')
        self.assertFalse(c.site_store().exists())
        changes=sources.alias_changes('second-name')
        sources.drop_alias('second-name',{str(f):info[0] for f,info in changes.items()})
        self.assertEqual(sources.ssh_settings(sources.Host('team-a')),before)

    def test_different_routes_and_native_site_are_not_silently_substituted(self):
        self.form('ssh-desktop','team-a','ssh://visitor@192.0.2.53:2253')
        self.assertIn(c.quick_sftp('team-a').source,('SSH 桌面书签','SSH 别名'))
        self.form('ssh-desktop','team-a','ssh://visitor@192.0.2.54:2253')
        with self.assertRaisesRegex(ValueError,'同名'): self.form('alias','conflict','team-a')
        with self.assertRaisesRegex(ValueError,'同名'): c.quick_desktop('team-a')
        self.assertNotIn('conflict',self.config.read_text())
        self.assertEqual(c.ssh_address('sftp://direct.invalid:2255').host,'direct.invalid')

    def test_alias_clone_rolls_back_on_route_mismatch(self):
        self.included.write_text(self.included.read_text()+'Match originalhost team-a\n  ProxyJump through-a\n')
        before=[p.read_bytes() for p in (self.config,self.included)]
        with self.assertRaisesRegex(ValueError,'名称绑定'): self.form('alias','new-name','team-a')
        self.assertEqual([p.read_bytes() for p in (self.config,self.included)],before)

    def test_generic_gui_error_uses_passwordless_openssh_diagnostics(self):
        ep=c.Endpoint('sftp','node','u',2255,'/data')
        for output,reason in [('Could not resolve hostname node','主机名'),('Connection refused','拒绝连接'),
                              ('Host key verification failed.','密钥'),('subsystem request failed','子系统')]:
            with self.subTest(output=output),patch.object(subprocess,'run',return_value=Mock(returncode=255,stderr=output)) as run:
                self.assertIn(reason,sftp_open.diagnose(ep))
                argv=run.call_args.args[0]
                self.assertEqual(argv[-4:],['-P','2255','--','u@node'])
                self.assertIn('-oStrictHostKeyChecking=yes',argv)
                self.assertIn('-oBatchMode=yes',argv)

    def test_explicit_port_22_never_uses_an_alias_default_port_in_files(self):
        ep=c.Endpoint('sftp','team-a','',22,'/files')
        direct=sftp_open.gvfs_endpoint(ep)
        self.assertEqual(direct,c.Endpoint('sftp','192.0.2.53','visitor',None,'/files'))
        self.included.write_text(self.included.read_text()+'  ProxyJump gateway\n')
        with self.assertRaisesRegex(ValueError,'终端 SFTP'): sftp_open.gvfs_endpoint(ep)
        self.assertEqual(ep.terminal_command(),['sftp','-P','22','--','team-a:/files/'])

    def test_encrypted_native_key_is_checked_before_a_filezilla_site_is_saved(self):
        key=self.root/'test-key'
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','test only','-f',str(key)],check=True)
        self.included.write_text(self.included.read_text()+'  IdentityFile '+str(key)+'\n')
        if not c.shutil.which('fzputtygen'): self.skipTest('FileZilla key reader unavailable')
        with patch.dict(os.environ,{'SSH_AUTH_SOCK':''}),self.assertRaisesRegex(ValueError,'导入'):
            self.form('site','encrypted','team-a')
        self.assertFalse(c.site_store().exists())
        self.assertEqual(c.ssh_address('team-a',directory=True).terminal_command(),['sftp','--','team-a'])


if __name__=='__main__':
    unittest.main()
