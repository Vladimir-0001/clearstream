"""The public governance docs (day 32): GOVERNANCE.md and CONTRIBUTING.md carry the owner's decided rules, link to
files that exist, and the README links both. They ship with every public release, so a rule that goes missing, or a
link that goes dead, must fail here rather than on GitHub."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOVERNANCE = (ROOT / 'GOVERNANCE.md').read_text()
CONTRIBUTING = (ROOT / 'CONTRIBUTING.md').read_text()
README = (ROOT / 'README.md').read_text()
# SECURITY.md is added by the public export's overlay, so it isn't in the private tree.
OVERLAY_ONLY = {'SECURITY.md'}


def _links(text):
    for m in re.finditer(r'\]\(([^)\s]+)\)', text):
        t = m.group(1)
        if not re.match(r'^(?:[a-z][a-z0-9+.-]*:|#|mailto:)', t):
            yield t.split('#')[0]


def test_governance_states_the_decided_rules():
    low = GOVERNANCE.lower()
    for need in ('whole scope', 'fork it and maintain your own', 'polite no', 'never the scope', 'only person who changes',
                 'triager', 'area maintainer', 'nobody on the ladder gets admin', 'ai coding agents', 'independent review',
                 'fuzz', 'merge result', 'never auto-merged', 'not a saas', 'no accounts with us', 'no tracking',
                 'what we won'):
        assert need.lower() in low, need
    assert '## What we won' in GOVERNANCE
    assert 'PRODUCT.md' not in GOVERNANCE + CONTRIBUTING + README.split('## 📚')[0]   # not in the public repo
    assert 'plugin' not in GOVERNANCE.lower()


def test_contributing_states_the_decided_rules():
    low = CONTRIBUTING.lower()
    for need in ('co-authored-by', 'release notes', 'fail first', 'untrusted', 'sign-in', 'member privacy', 'host helper', 'networking and fetchers',
                 'updates', 'the build and ci', 'security review', 'pytest', 'issues', 'fork it'):
        assert need.lower() in low, need


def test_links_resolve_and_readme_links_both_docs():
    for doc, text in (('GOVERNANCE.md', GOVERNANCE), ('CONTRIBUTING.md', CONTRIBUTING)):
        for target in _links(text):
            assert target in OVERLAY_ONLY or (ROOT / target).exists(), f'{doc} links {target}, which is missing'
    assert '(GOVERNANCE.md)' in README and '(CONTRIBUTING.md)' in README


def test_docs_stay_plain_and_private_free():
    both = GOVERNANCE + CONTRIBUTING
    assert not re.search(r'(?:\d{1,3}\.){3}\d{1,3}|\.ts\.net|/home/|@[a-z0-9-]+\.[a-z]{2,}', both)
    for word in ('tailnet', 'Jetson', 'Gitea', 'T3 Code', 'Pushover'):
        assert word not in both, word
