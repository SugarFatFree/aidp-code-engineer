"""命令分片的定向测试读取器；显式声明所需片，不递归聚合整条流程。"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[3]
SPRINT_DEV_PARTS = (
    "formal-preflight", "formal-existing", "formal-increment", "formal-docs",
    "formal-reversal", "formal-development", "formal-writeback", "formal-completion",
    "output-examples",
)


def sprint_dev_text(*parts):
    """读取测试明确依赖的权威片；拼写/缺文件立即失败，不回退旧命令正文。"""
    if not parts or any(part not in SPRINT_DEV_PARTS for part in parts):
        raise ValueError(f"必须明确指定 sprint-dev 分片：{parts!r}")
    return "\n".join((REPO / ".aidp/flows/sprint-dev" / f"{part}.md").read_text(
        encoding="utf-8") for part in parts)


def version_case_selection_python():
    """取实际版本选集围栏，缺失即失败；不在测试里另造一份空选集流程。"""
    text = (REPO / '.aidp/flows/sprint-aiauto-test/phase-2-1.md').read_text(encoding='utf-8')
    match = re.search(r"<<'VERSION_CASES'\n(.*?)\nVERSION_CASES", text, re.S)
    if match is None:
        raise AssertionError('版本选集 VERSION_CASES 围栏缺失')
    return match[1]


def frozen_case_fixture(root):
    """真实部署提交中的人工主集/研发补集，混入增量册和历史册作排除反例。"""
    sys.path.insert(0, str(REPO / '.aidp/scripts'))
    import build_unit_test as unit

    def write(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git('init', '-q')
    git('config', 'user.name', 'fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    for directory in ('正式用例', '研发自测'):
        write(f'docs/testing/V1/{directory}/00_索引.md', '# 索引\n[用例](02_用例.md)\n')
        write(f'docs/testing/V1/{directory}/_开发期用例增量.md', '### TC-888 仅为线索\n')
    write('docs/testing/V1/正式用例/02_用例.md', '### TC-001 人工用例\n步骤\n')
    write('docs/testing/V1/研发自测/02_用例.md', '### TC-001 重复用例\n步骤\n### TC-002 补充用例\n步骤\n')
    write('docs/testing/V0/正式用例/00_索引.md', '# 历史索引\n')
    write('docs/testing/V0/正式用例/02_回归用例.md', '[回归]\n### TC-999 历史用例\n步骤\n')
    git('add', '-A')
    git('commit', '-qm', 'deployed case books')
    commit = git('rev-parse', 'HEAD')
    catalog = unit.case_catalog(root, 'V1', commit)
    acceptance = dict(catalog, version='V1', acceptance_tests=[], dependencies=[],
                      browser_only=['TC-001', 'TC-002'],
                      cases=[{'id': case, 'test_files': []} for case in ('TC-001', 'TC-002')])
    relative = 'docs/testing/V1/验收/acceptance.json'
    write(relative, json.dumps(acceptance, ensure_ascii=False))
    plan = {'version': 'V1', 'build': 'b1', 'commit': commit,
            'acceptance_baseline': {'path': relative, 'sha256': hashlib.sha256((root / relative).read_bytes()).hexdigest()},
            'case_sources': catalog['case_sources']}
    return unit, plan
