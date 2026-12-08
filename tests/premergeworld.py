"""tangentswarm #65 / #172: a real scratch repo for the pre-merge tests: main, a Human Review
head and Ready heads, pushed to a bare origin. conftest.py makes the world fixture from
make_world, so no test module imports a fixture from another one."""
import subprocess


class Scratch:
    def __init__(self, path):
        self.dir, self.main = str(path), None

    def ensure_main(self):
        return self.main

    def ensure(self, *a):
        pass


def run(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def make_world(tmp_path):
    w = tmp_path / 'w'
    w.mkdir()
    run(w, 'init', '-q', '-b', 'main')
    run(w, 'config', 'user.email', 't@example.com')
    run(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'base')
    main = run(w, 'rev-parse', 'HEAD')

    def branch(name, path, text, base=main):
        run(w, 'checkout', '-q', '-b', name, base)
        (w / path).write_text(text)
        run(w, 'add', '.')
        run(w, 'commit', '-qm', name)
        return run(w, 'rev-parse', 'HEAD')
    h = dict(main=main, hr1=branch('hr1', 'b.txt', 'hr1\n'), c=branch('c', 'b.txt', 'C\n'),
             z=branch('z', 'z.txt', 'z\n'), st2=branch('st2', 's.txt', 's\n'))
    origin = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', str(origin))
    run(w, 'push', '-q', str(origin), f"{h['hr1']}:refs/heads/work", f"{main}:refs/heads/main")
    s = Scratch(w / '.git')
    s.main = main
    return w, s, h, origin
