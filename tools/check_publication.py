"""发布目录检查：只报告文件与问题类型，不输出密钥或个人标记原文。"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_DLLS = {'native/build_text/text_bridge.dll', 'native/build/selftest_bridge.dll'}
PROFILE_FILES = {
    'ajie.json', 'avatar.png', 'backup.json', 'archived_notices.json', 'group_knowledge_seed.json',
    'knowledge_seed.json', 'applied_upgrade.json', '曲库.json', '.env',
    'bot_config.json', 'members_config.json', 'llm_config.json',
    'bot_config.example.json', 'members_config.example.json', 'llm_config.example.json', 'knowledge_seed.example.json',
}
SECRET_PATTERNS = {
    'possible_api_key': re.compile(r'(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}'),
    'possible_github_token': re.compile(r'(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,})'),
    'private_key': re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    'absolute_user_path': re.compile(r'[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"\x00]+', re.IGNORECASE),
    'possible_phone_number': re.compile(r'(?<![A-Za-z0-9_])1[3-9][0-9]{9}(?![A-Za-z0-9_])'),
}


def _publication_files(root, findings):
    for folder, dirs, files in root.walk():
        allowed = []
        for name in sorted(dirs):
            if name == '.git':
                continue
            if name in ('.runtime', 'logs', '__pycache__', '.venv', 'venv', '.build') or name.startswith(('snapshot_', 'ghidra_')):
                label = (folder / name).relative_to(root).as_posix()
                findings.append({'file': label, 'kind': 'runtime_or_legacy_directory'})
            else:
                allowed.append(name)
        dirs[:] = allowed
        for name in sorted(files):
            if name != '.git':
                yield folder / name


def inspect(root, private_markers=()):
    findings, count, total = [], 0, 0
    for path in _publication_files(root, findings):
        if not path.is_file():
            continue
        count += 1
        raw = path.read_bytes()
        total += len(raw)
        label = path.relative_to(root).as_posix()
        if path.name.lower() in PROFILE_FILES:
            findings.append({'file': label, 'kind': 'instance_data'})
        if path.suffix.lower() in ('.pyc','.obj','.pdb','.lib','.exp','.exe','.dmp','.db','.sqlite','.sqlite3','.bak','.zip'):
            findings.append({'file':label,'kind':'unnecessary_or_private_artifact'})
        if path.suffix.lower() == '.dll' and label not in ALLOWED_DLLS:
            findings.append({'file':label,'kind':'unexpected_binary'})
        # 原生文件中的标记也可能是 UTF-16，起点不一定对齐。
        variants = (raw.decode('utf-8', errors='ignore'), raw.decode('utf-16le', errors='ignore'),
                    raw[1:].decode('utf-16le', errors='ignore'))
        for kind, pattern in SECRET_PATTERNS.items():
            if any(pattern.search(text) for text in variants):
                findings.append({'file':label,'kind':kind})
        if any(marker and (marker.encode('utf-8') in raw or marker.encode('utf-16le') in raw)
               for marker in private_markers):
            findings.append({'file':label,'kind':'known_private_marker'})
    return {'passed':not findings,'files_scanned':count,'bytes_scanned':total,'findings':findings}


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-markers-file',type=Path,help='可选：发布目录外的本地标记清单，不会输出其内容')
    args=parser.parse_args()
    markers=[]
    if args.private_markers_file:
        data=json.loads(args.private_markers_file.read_text(encoding='utf-8'))
        markers=data.get('private_markers',[]) if isinstance(data,dict) else data
        if not isinstance(markers,list) or not all(isinstance(value,str) for value in markers):
            parser.error('标记清单应为字符串列表，或含 private_markers 列表的 JSON 对象')
    result=inspect(ROOT,markers)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['passed'] else 1)
