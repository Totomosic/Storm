"""Trusted Linux launcher. Compiler and engines get no network sockets, service
credentials, host PIDs, host home/state, or writable host files except compile output."""
import ctypes
import ctypes.util
import errno
import json
import os
import pathlib
import resource
import sys


def engine_env():
    return {'PATH':'/usr/bin:/bin','LANG':'C','LC_ALL':'C','HOME':'/tmp','TMPDIR':'/tmp'}


def bwrap_command(ro, rw, argv, chdir):
    # Only server-owned callers construct these tuples. No path/command is taken
    # from the HTTP interface. Arguments go directly to execve (never a shell).
    spec=dict(ro=[(str(a),b) for a,b in ro],rw=[(str(a),b) for a,b in rw],
              argv=list(argv),chdir=chdir)
    return [sys.executable, '-I', str(pathlib.Path(__file__).resolve()), json.dumps(spec)]


def engine_command(binary):
    return bwrap_command([(str(pathlib.Path(binary).resolve()),'/opt/engine')],[],['/opt/engine'],'/tmp')


def seccomp_fd():
    lib=ctypes.CDLL('libseccomp.so.2',use_errno=True)
    ptr=ctypes.c_void_p
    lib.seccomp_init.argtypes=[ctypes.c_uint32];lib.seccomp_init.restype=ptr
    lib.seccomp_syscall_resolve_name.argtypes=[ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes=[ptr,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint]
    lib.seccomp_export_bpf.argtypes=[ptr,ctypes.c_int];lib.seccomp_release.argtypes=[ptr]
    ctx=lib.seccomp_init(0x7fff0000)
    if not ctx: raise RuntimeError('cannot initialise syscall filter')
    fd=os.memfd_create('storm-lab-filter',flags=0)
    try:
        for name in ('socket socketpair socketcall connect accept accept4 bind listen '
                     'io_uring_setup io_uring_enter io_uring_register ptrace process_vm_readv '
                     'process_vm_writev pidfd_getfd kcmp bpf userfaultfd perf_event_open '
                     'unshare setns mount umount2 pivot_root open_tree fsopen fsmount '
                     'move_mount mount_setattr keyctl add_key request_key open_by_handle_at '
                     'reboot kexec_load init_module finit_module delete_module').split():
            n=lib.seccomp_syscall_resolve_name(name.encode())
            if n>=0 and lib.seccomp_rule_add(ctx,0x50000|errno.EPERM,n,0)<0:
                raise RuntimeError('cannot configure syscall filter')
        if lib.seccomp_export_bpf(ctx,fd)<0:raise RuntimeError('cannot export syscall filter')
    finally:lib.seccomp_release(ctx)
    os.lseek(fd,0,0);os.set_inheritable(fd,True)
    return fd


def main(spec):
    b='/usr/bin/bwrap'
    if not os.path.isfile(b):raise RuntimeError('bubblewrap required')
    if os.geteuid()==0:raise RuntimeError('run Storm Lab as an unprivileged user')
    compile_job=bool(spec['rw'])
    def limit(name,value):
        old=resource.getrlimit(name)[1]
        value=min(old,value) if old>=0 else value
        resource.setrlimit(name,(value,value))
    limit(resource.RLIMIT_CORE,0);limit(resource.RLIMIT_NOFILE,128)
    limit(resource.RLIMIT_AS,(1450 if compile_job else 640)*1024**2)
    limit(resource.RLIMIT_FSIZE,(128 if compile_job else 8)*1024**2)
    limit(resource.RLIMIT_CPU,900 if compile_job else 900)
    fd=seccomp_fd()
    a=[b,'--die-with-parent','--new-session','--unshare-user','--unshare-pid',
       '--unshare-ipc','--unshare-uts','--cap-drop','ALL','--proc','/proc','--dev','/dev',
       '--tmpfs','/tmp','--dir','/usr','--dir','/opt','--dir','/etc']
    # Only system libraries are needed by engines; compilers also need their
    # trusted tools and headers. Never expose /, /home, /etc or service state.
    paths=['/usr/lib','/usr/lib64','/lib','/lib64']
    if compile_job:paths+=['/usr/bin','/bin','/usr/include','/usr/libexec','/usr/share/gcc',
                            '/usr/aarch64-linux-gnu','/usr/x86_64-linux-gnu']
    for name in paths:
        if os.path.islink(name):a+=['--symlink',os.readlink(name),name]
        elif os.path.exists(name):a+=['--ro-bind',name,name]
    # Oracle/RHEL binutils may resolve /usr/bin/ld through /etc/alternatives/ld.
    # Re-create just that trusted toolchain symlink; never expose /etc wholesale.
    linker_alt='/etc/alternatives/ld'
    if compile_job and os.path.islink(linker_alt):
        linker=os.path.realpath(linker_alt)
        if not linker.startswith('/usr/bin/') or not os.path.isfile(linker):
            raise RuntimeError('unsupported linker alternative: expected a system /usr/bin linker')
        a+=['--dir','/etc/alternatives','--symlink',linker,linker_alt]
    if os.path.isfile('/etc/ld.so.cache'):a+=['--ro-bind','/etc/ld.so.cache','/etc/ld.so.cache']
    for k,flag in [('ro','--ro-bind'),('rw','--bind')]:
        for src,dst in spec[k]:a += [flag,src,dst]
    a+=['--chdir',spec['chdir'],'--seccomp',str(fd),'--']+spec['argv']
    os.execve(b,a,engine_env())


if __name__=='__main__':
    try:main(json.loads(sys.argv[1]))
    except Exception as e:print('Storm Lab isolation failed:',e,file=sys.stderr);sys.exit(126)
