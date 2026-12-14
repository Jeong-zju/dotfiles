"""Regression tests for workbench connection files, addresses and client dispatch."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import catalog
import connections as c
import management
import sftp_open


class ConnectionsTest(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root/'run').mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ,{'HOME':str(root),'XDG_CONFIG_HOME':str(root/'cfg'),
                                                'XDG_RUNTIME_DIR':str(root/'run'),'XDG_DATA_HOME':str(root/'data'),
                                                'XDG_STATE_HOME':str(root/'state')}))

    def test_ssh_alias_ipv6_and_remote_path(self):
        ep=c.parse_address('sftp://alice@[::1]:2222/实验%20资料','sftp')
        self.assertEqual(c.parse_address(ep.uri,'sftp'),ep)
        self.assertEqual(ep.terminal_command(),['sftp','-P','2222','--','alice@[::1]:/实验 资料/'])
        self.assertEqual(c.parse_address('host:/[原始]/a b','sftp').terminal_command()[-1],'host:/[原始]/a b/')
        self.assertEqual(c.parse_address('lab:/some folder','sftp').uri,'sftp://lab/some%20folder')
        self.assertEqual(c.parse_address('ssh -p 2222 user@alias','sftp').uri,'sftp://user@alias:2222')
        self.assertEqual(c.from_host(c.sources.Host('ssh')).uri,'sftp://ssh')
        self.assertEqual(c.parse_address('server','desktop').scheme,'rdp')

    def test_reject_secrets_options_and_invalid_ports(self):
        for page,raw in [('desktop','rdp://u:do-not-store@host'),('desktop','vnc://host?password=do-not-store'),
                         ('desktop','file:///tmp/input'),('sftp','ssh -o ProxyCommand=x host'),('sftp','host:65536'),
                         ('sftp','sftp://host/%0a'),('sftp','-option')]:
            with self.subTest(raw=raw),self.assertRaises(ValueError) as err:
                c.parse_address(raw,page)
            self.assertNotIn('do-not-store',str(err.exception))

    def test_native_filezilla_names_credentials_and_updates(self):
        path=c.cat.config_dir()/'filezilla/sitemanager.xml'
        path.parent.mkdir(parents=True)
        xml='<FileZilla3><Servers><Folder>Team/A<Server><Host>host</Host><Protocol>1</Protocol><Name>Node\\B</Name><Pass>private-test</Pass></Server><Server><Protocol>0</Protocol></Server></Folder></Servers></FileZilla3>'
        path.write_text(xml)
        rows,errors=c.inventory('sftp')
        self.assertFalse(errors); self.assertEqual(len(rows),1)
        self.assertEqual(c.client_command('sftp',rows[0]),['filezilla','--site',r'0/Team\/A/Node\\B'])
        self.assertEqual(c.quick_sftp(rows[0].name).key,rows[0].key)
        self.assertNotIn('private-test',repr(rows))
        path.write_text(xml.replace('Node','Other Node'))
        self.assertEqual(c.inventory('sftp')[0][0].name,r'Other Node\B')

    def test_sftp_uses_saved_desktop_name_for_list_quick_connect_and_terminal(self):
        desktop=c.save_bookmark('sample-workstation',c.parse_address('ssh://alice@192.0.2.72:2222','desktop'))
        c.save_settings(dict(c.cat.prefs(),sftp_recent=['sftp://sample-workstation','sftp://alice@192.0.2.72:2222']))
        rows,warnings=c.inventory('sftp')
        self.assertEqual((len(rows),warnings),(1,[]))
        row=c.quick_sftp('SAMPLE-WORKSTATION')
        self.assertEqual(row.key,rows[0].key)
        self.assertEqual(row.meta['desktop_bookmark'],desktop.meta['bookmark'])
        ep=row.meta['endpoint']
        self.assertEqual(c.client_command('sftp',row),['nautilus','--new-window','sftp://alice@192.0.2.72:2222'])
        self.assertEqual(ep.terminal_command(),['sftp','-P','2222','--','alice@192.0.2.72'])
        overridden=c.quick_sftp('bob@sample-workstation:2201/data set').meta['endpoint']
        self.assertEqual(overridden.uri,'sftp://bob@192.0.2.72:2201/data%20set')
        self.assertEqual(c.quick_sftp('sample-workstation:/').meta['endpoint'].uri,ep.uri+'/')
        self.assertEqual(c.quick_sftp('sftp://sample-workstation').meta['endpoint'].host,'sample-workstation')
        c.remember('sftp',ep)
        self.assertEqual(c.cat.prefs()['sftp_recent'],[ep.uri])
        # Once upgraded, successfully opened literal hostnames keep their identity.
        c.remember('sftp',c.parse_address('sftp://sample-workstation','sftp'))
        self.assertIn('sample-workstation',[i.meta['endpoint'].host for i in c.inventory('sftp')[0]])

    def test_quick_connect_handles_conflicts_and_shared_removal(self):
        original=c.save_bookmark('lab',c.parse_address('ssh://alice@[::1]:2202','desktop'))
        other=c.save_bookmark('lab',c.parse_address('sftp://other/data','sftp'))
        c.save_desktop_profile(c.parse_address('rdp://example.invalid:3391','desktop'),name='RDP only')
        with self.assertRaisesRegex(ValueError,'多个连接同名'): c.quick_sftp('lab')
        rows,warnings=c.inventory('sftp')
        self.assertEqual((len(rows),warnings),(2,[]))
        mirror=next(i for i in rows if i.meta.get('desktop_bookmark'))
        self.assertEqual(mirror.meta['endpoint'].uri,'sftp://alice@[::1]:2202')
        plan=management.prepare('sftp',mirror)
        self.assertIn('两页',plan.effect)
        c.save_bookmark('renamed',original.meta['endpoint'],original.meta['bookmark'])
        with self.assertRaisesRegex(ValueError,'变更'): management.remove_local('sftp',mirror,plan)
        row=c.quick_sftp('renamed')
        management.remove_local('sftp',row,management.prepare('sftp',row))
        self.assertEqual([i.key for i in c.inventory('sftp')[0]],[other.key])
        self.assertEqual(c.inventory('desktop')[0][0].name,'RDP only')

    def test_file_manager_records_success_only_after_mount_and_launch(self):
        ep=c.parse_address('sftp://alice@example.invalid','sftp')
        home=ep.uri+'/home/alice'
        with patch.object(sftp_open,'mounted_location',side_effect=ValueError('访问被拒绝')),patch.object(sftp_open.subprocess,'Popen') as app:
            with self.assertRaisesRegex(ValueError,'访问被拒绝'): sftp_open.open_location(ep)
            app.assert_not_called()
        with patch.object(sftp_open,'mounted_location',return_value=home),patch.object(sftp_open.subprocess,'Popen') as app:
            app.return_value.wait.return_value=1
            with self.assertRaisesRegex(ValueError,'文件管理器启动失败'): sftp_open.open_location(ep)
            self.assertNotIn('sftp_recent',catalog.prefs())
            app.return_value.wait.return_value=0
            self.assertIn('/home/alice',sftp_open.open_location(ep))
            self.assertEqual(app.call_args.args[0],['nautilus','--new-window',home])
        self.assertEqual(catalog.prefs()['sftp_recent'],[ep.uri])

    def test_bookmark_conflicts_removal_and_recent_limit(self):
        ep=c.parse_address('sftp://host/data','sftp')
        key=c.save_bookmark('资料',ep).key
        first=c.inventory('sftp')[0][0].meta['bookmark']
        self.assertEqual(c.save_bookmark('改名',ep,first).key,key)
        with self.assertRaises(ValueError): c.save_bookmark('过期修改',ep,first)
        saved=c.inventory('sftp')[0][0]
        self.assertEqual(c.client_command('sftp',saved),['nautilus','--new-window',ep.uri])
        c.remove_entry('sftp',saved)
        self.assertEqual(c.inventory('sftp')[0],[])
        for i in range(22): c.remember('desktop',c.parse_address('host'+str(i),'desktop'))
        c.remember('desktop',c.parse_address('host9','desktop'))
        rows,_=c.inventory('desktop')
        self.assertEqual(len(rows),18); self.assertEqual(rows[0].name,'host9')
        self.assertEqual(len({i.key for i in rows}),len(rows))
        c.remove_entry('desktop',rows[0])
        self.assertEqual(len(c.inventory('desktop')[0]),17)

    def test_native_profile_domain_custom_directory_and_permissions(self):
        from gi.repository import GLib
        folder=Path.home()/'my profiles'; pref=catalog.config_dir()/'remmina/remmina.pref'
        pref.parent.mkdir(parents=True)
        pref.write_text('[remmina_pref]\ndatadir_path='+str(folder)+'\n')
        ep=c.parse_address('rdp://LAB%5Calice@[::1]:3390','desktop')
        profile=c.save_desktop_profile(ep)
        self.assertEqual(profile.parent,folder)
        self.assertEqual(profile.stat().st_mode & 0o777,0o600)
        native=GLib.KeyFile(); native.load_from_file(str(profile),GLib.KeyFileFlags.NONE)
        for name,value in [('server','[::1]:3390'),('protocol','RDP'),('domain','LAB'),('username','alice')]:
            self.assertEqual(native.get_string('remmina',name),value)
        self.assertNotIn('password',native.get_keys('remmina')[0])
        rows,errors=c.inventory('desktop')
        self.assertFalse(errors); self.assertEqual(rows[0].name,ep.label)
        self.assertEqual(c.client_command('desktop',rows[0]),['remmina','--connect',str(profile)])
        quick=c.client_command('desktop',c.remote_item('desktop',ep,'最近打开'))
        self.assertEqual(quick[:2],['remmina','--connect'])
        temporary=Path(quick[2])
        self.assertTrue(temporary.is_relative_to(Path(os.environ['XDG_RUNTIME_DIR'])))
        self.assertEqual(temporary.stat().st_mode & 0o777,0o600)
        native.load_from_file(str(temporary),GLib.KeyFileFlags.NONE)
        self.assertEqual(native.get_string('remmina','server'),'[::1]:3390')
        self.assertEqual(native.get_integer('remmina','disablepasswordstoring'),1)
        self.assertEqual(len(c.inventory('desktop')[0]),1)

    def test_damaged_recent_records_leave_other_sources_available(self):
        catalog.write_atomic(catalog.state_dir()/'catalog.json','{"sftp_recent":{},"sftp_bookmarks":[null]}')
        rows,warnings=c.inventory('sftp')
        self.assertEqual(rows,[]); self.assertTrue(warnings)
        with self.assertRaises(ValueError): c.remember('sftp',c.parse_address('host','sftp'))


if __name__=='__main__':
    unittest.main()
