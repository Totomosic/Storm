import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import lab_build as b

class BuildTests(unittest.TestCase):
    def test_ref_validation_before_network(self):
        with tempfile.TemporaryDirectory() as t:
            for value in ['codex','origin/codex','-abcdef','abc','deadbeef; touch x','A'*41,3]:
                with self.subTest(value=value):
                    with self.assertRaisesRegex(b.BuildError,'hexadecimal'):
                        b._resolve(Path(t)/'repo',value,lambda:False,lambda x:None)

    def mocked_tree(self, paths):
        sha='a'*40
        rows=[(b'160000 commit '+b.SPDLOG_SHA.encode()+b'\tStorm-Lib/vendor/spdlog\0')]
        blobs={}
        for mode,name,contents in paths:
            id=hashlib.sha1(contents).hexdigest()
            rows.append(mode.encode()+b' blob '+id.encode()+b'\t'+name.encode()+b'\0')
            blobs[id]=contents
        def fake(repo,args,cb,**kw):
            if args[0]=='ls-tree':return b''.join(rows)
            if args[:2]==['cat-file','-s']:return str(len(blobs[args[-1]]))
            if args[:2]==['cat-file','blob']:return blobs[args[-1]]
            raise AssertionError(args)
        return patch.object(b,'_git',side_effect=fake)

    def test_regular_source_only(self):
        with tempfile.TemporaryDirectory() as t, self.mocked_tree([
             ('100644','Storm-Lib/src/p.h',b'// hi'),
             ('100644','Storm-Cli/src/main.cpp',b'int main() {}')]):
            base=Path(t); b._extract(base/'repo','a'*40,base/'sources',lambda:False)
            self.assertEqual((base/'sources/Storm-Cli/src/main.cpp').read_bytes(),b'int main() {}')

    def test_symlink_and_traversal_rejected(self):
        for mode,name in [('120000','Storm-Cli/src/main.cpp'),('100644','Storm-Lib/src/../../outside.h'),
                          ('100755','Storm-Lib/src/program.cpp'),('100644','Storm-Lib/src/config.sh')]:
            with tempfile.TemporaryDirectory() as t, self.mocked_tree([(mode,name,b'bad')]):
                with self.assertRaises(b.BuildError):
                    b._extract(Path(t)/'repo','a'*40,Path(t)/'sources',lambda:False)

    def test_nnue_source_rejected(self):
        with tempfile.TemporaryDirectory() as t, self.mocked_tree([
            ('100644','Storm-Cli/src/main.cpp',b'Use NNUE')]):
            with self.assertRaisesRegex(b.BuildError,'NNUE'):
                b._extract(Path(t)/'repo','a'*40,Path(t)/'sources',lambda:False)

    def test_cancel_and_timeout(self):
        with self.assertRaisesRegex(b.BuildError,'Cancelled'):
            b._process(['/usr/bin/true'], lambda:True)
        with self.assertRaisesRegex(b.BuildError,'timed out'):
            b._process(['/usr/bin/sleep','10'],lambda:False,timeout=.1)

    def test_cache_verified_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as t:
            cache=Path(t)
            def fake_extract(repo,revision,src,cancelled):
                p=src/'Storm-Cli/src/main.cpp';p.parent.mkdir(parents=True);p.write_text('int main() {}')
            def fake_process(cmd,cancelled,**kw):
                Path(cmd[-1]).write_bytes(b'\x7fELFrunnable')
            with patch.object(b,'_extract',side_effect=fake_extract), \
                 patch.object(b,'_sandbox_command',side_effect=lambda s,w,ss:['compiler',w/'storm']), \
                 patch.object(b,'_process',side_effect=fake_process), \
                 patch.object(b,'_probe',return_value='uciok'):
                p,m=b._compile(cache,'a'*40,cache,'compiler','deps',lambda x:None,lambda:False)
                self.assertFalse(m['cached'])
                p2,m2=b._compile(cache,'a'*40,cache,'compiler','deps',lambda x:None,lambda:False)
                self.assertEqual(p,p2);self.assertTrue(m2['cached'])
                p.chmod(0o644);p.write_bytes(b'altered')
                with self.assertRaisesRegex(b.BuildError,'invalid'):
                    b._compile(cache,'a'*40,cache,'compiler','deps',lambda x:None,lambda:False)

    def test_ancestry_from_real_commit_graph(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-c","user.name=Storm Lab","-c","user.email=fixture@example.invalid",*args],cwd=cwd,stderr=subprocess.DEVNULL,text=True).strip()
            git("init");git("commit","--allow-empty","-m","root")
            root=git("rev-parse","HEAD")
            git("commit","--allow-empty","-m","baseline")
            base=git("rev-parse","HEAD")
            git("commit","--allow-empty","-m","includes baseline")
            child=git("rev-parse","HEAD")
            git("checkout","--detach",root);git("commit","--allow-empty","-m","diverged")
            diverged=git("rev-parse","HEAD")
            self.assertTrue(b._includes_baseline(cwd/".git",base,child,lambda:False))
            self.assertFalse(b._includes_baseline(cwd/".git",base,diverged,lambda:False))
            with self.assertRaises(b.BuildError):
                b._includes_baseline(cwd/".git",base,"0"*40,lambda:False)

    def test_reachable_resolution_rejects_dangling_cached_commit(self):
        with tempfile.TemporaryDirectory() as t:
            db=Path(t)
            (db/'HEAD').touch()
            def fake(repo,args,cb,**kw):
                if args[0]=='fetch':return ''
                if args[0]=='rev-parse':return ('a' if args[-1].startswith('refs/') else 'b')*40
                if args[0]=='for-each-ref':return 'a'*40
                if args[0]=='merge-base':raise b.BuildError('Build operation failed (exit 1):')
                raise AssertionError(args)
            with patch.object(b,'_git',side_effect=fake):
                with self.assertRaisesRegex(b.BuildError,'reachable'):
                    b._resolve(db,'b'*7,lambda:False,lambda x:None)

if __name__=='__main__':
    unittest.main()
