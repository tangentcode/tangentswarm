"""A fake gh for alerts.incident (tangentswarm #333): issue create, the node-id reads, the
addProjectV2ItemById add and gh api rate_limit. No network."""
import json


class FakeGh:
    def __init__(self, n=90, fail=None, reset=None):
        self.n, self.calls, self.reset = n, [], reset
        self.fail = dict(fail or {})  # step -> [error text, ...]: one raise per entry

    @staticmethod
    def step(argv):
        if argv[:3] == ['gh', 'issue', 'create']:
            return 'create'
        if argv[:3] == ['gh', 'api', 'rate_limit']:
            return 'rate_limit'
        if argv[:2] == ['gh', 'api'] and argv[2].startswith('repos/'):
            return 'node'
        if argv[:3] == ['gh', 'api', 'graphql'] and any('addProjectV2ItemById' in a for a in argv):
            return 'add'
        if argv[:3] == ['gh', 'api', 'graphql']:
            return 'project'
        return 'other'

    def steps(self):
        return [self.step(a) for a in self.calls]

    def __call__(self, argv):
        self.calls.append(argv)
        s = self.step(argv)
        if self.fail.get(s):
            raise RuntimeError(f"{' '.join(argv[:3])}...: {self.fail[s].pop(0)}")
        if s == 'create':
            url = f'https://github.com/tangentcode/methodology/issues/{self.n}'
            self.n += 1
            return url + '\n'
        if s == 'node':
            return f"I_{argv[2].split('/')[-1]}\n"
        if s == 'project':
            return 'PVT_6\n'
        if s == 'rate_limit':
            return json.dumps({'resources': {'graphql': {'reset': self.reset}}}) if self.reset else '{}'
        return '{}'
