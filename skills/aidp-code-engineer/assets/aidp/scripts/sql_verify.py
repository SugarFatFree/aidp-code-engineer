#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""部署 SQL 离线拆分/计数及授权参照库逐条验证（约定 37.3-12/13）。

run 是全程只读的明确例外：配置 enabled 默认 false，且须有既有 execution_context
的 migration-rehearsal 授权链；authorize 绑定版本、单轨、文件 SHA256、连接指纹与执行器。
每条语句前重验 revision 和绑定。只执行显式选中的增量或全量，排除 99_ 回滚脚本。

连接仅取 AIDP_SQL_VERIFY_DRIVER / AIDP_SQL_VERIFY_CONNECT(JSON)。通用 DB-API 不足以证明
DDL 无变化；缺方言快照适配器时按未执行处理，不能把“没抛异常”当成功。内置 sqlite3
适配器用于离线回归；其它库通过 AIDP_SQL_VERIFY_EXECUTOR=module:factory 接入，工厂
接收 env，返回 execute/sql、snapshot、rollback、close、expected_error 协议的执行器。
快照须涵盖该授权参照库的元数据与数据；不实现完整快照的适配器不得用于验证。

DDL 可能自动提交，不能承诺回滚。发现状态变化/非预期异常立即停止；DML 执行后回滚。
只有逐条标明“重复执行报不存在可忽略”的尾部 DROP CONSTRAINT，且适配器核对到
“约束不存在”的驱动错误码，才计预期错误。权限/网络/语法异常一律不是预期错误。

split/count/status 离线只读；authorize 只落授权记录；run --write-note 写建表说明。
退出：0=成功，1=已执行但失败，2=参数或 SQL 不适用，3=未执行（部署前须验证）。
"""
import sys
from pathlib import Path
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import argparse
import datetime
import hashlib
import importlib
import json
import os
import re

import aidp_config
import sql_split

NOTE_HEADING = "SQL 逐条验证"
NOT_RUN_LINE = "- SQL 逐条验证：未执行（部署前须验证）"
NOTE_LINE_RE = re.compile(r"^[-*]?\s*SQL 逐条验证\s*[:：].*$", re.M)
NOTE_NUMS_RE = re.compile(r"语句总数\s*(\d+)\s*[，,]\s*成功\s*(\d+)\s*[，,]\s*预期内报错\s*(\d+)(?:\s*[，,]\s*意外报错\s*(\d+))?")
DML_RE = re.compile(r"^(?:INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.I)
_SECRET_KEY_RE = re.compile(r"pass(?:word|wd)?|pwd|secret|token|credential|key", re.I)
_USERINFO_RE = re.compile(r"(://[^/\s:@]+:)[^/\s@]+(@)")


class ExecutorError(ValueError):
    """环境不可用；消息只写分类，禁止回显驱动异常中的 SQL/连接参数。"""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=repr).encode()).hexdigest()


def collect_files(paths):
    out=[]
    for path in paths:
        p=Path(path)
        if not p.exists():raise ValueError("SQL 路径不存在")
        files=sorted(p.glob('*.sql')) if p.is_dir() else [p]
        for f in files:
            if f not in out:out.append(f)
    return out


def split_file(path):
    text=Path(path).read_text(encoding='utf-8')
    stmts=sql_split.split_statements(text)
    blocks=sql_split.find_blocks(text)
    prev=0
    for st in stmts:
        st['kind']=sql_split.statement_kind(st['text'])
        comments=sql_split.comment_text('\n'.join(text.splitlines()[prev:st['start_line']-1]))
        st['expected_missing']=(st['kind']=='drop_constraint' and all(x in comments for x in ('重复执行','不存在','可忽略')))
        st['expect_zero']='sql-verify: expect-zero' in comments
        prev=st['end_line']
    for i,st in enumerate(stmts[:-1]):
        if st['kind']=='select' and stmts[i+1]['kind']=='guarded_update':st['expect_zero']=True
    plain=not any(blocks.values()) and all(st['terminated'] for st in stmts)
    return {'file':str(path),'statements':stmts,'blocks':blocks,'plain':plain,'total':len(stmts),
            'sha256':hashlib.sha256(text.encode()).hexdigest()}


def version_scripts(root, version, scope='all'):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',version) or version in ('.','..'):raise ValueError('非法版本标识')
    base=Path(root).resolve()/'docs/deployment'/version/'sql'
    tracks=('增量','全量') if scope=='all' else (scope,)
    if any(t not in ('增量','全量') for t in tracks):raise ValueError('须选增量或全量')
    out=[]
    for track in tracks:
        for f in sorted((base/track).glob('*.sql')):
            if f.name.startswith('99_'):continue
            if base not in f.resolve().parents:raise ValueError('SQL 路径越出部署目录')
            out.append(f)
    return out


def version_statement_total(root,version):
    return sum(split_file(f)['total'] for f in version_scripts(root,version))


def make_masker(connect):
    secrets=set()
    def walk(node):
        if isinstance(node,dict):
            for k,v in node.items():
                if _SECRET_KEY_RE.search(str(k)) and isinstance(v,(str,int)) and str(v):secrets.add(str(v))
                walk(v)
        elif isinstance(node,list):
            for v in node:walk(v)
    walk(connect)
    def mask(text):
        text=_USERINFO_RE.sub(r'\1***\2',str(text))
        for secret in sorted(secrets,key=len,reverse=True):text=text.replace(secret,'***')
        return text
    return mask


def connection_binding(env=None):
    env=os.environ if env is None else env
    driver=env.get('AIDP_SQL_VERIFY_DRIVER','').strip()
    try:params=json.loads(env.get('AIDP_SQL_VERIFY_CONNECT',''))
    except ValueError:raise ExecutorError('缺连接信息或 JSON 非法：AIDP_SQL_VERIFY_DRIVER / AIDP_SQL_VERIFY_CONNECT') from None
    if not driver or not isinstance(params,dict):raise ExecutorError('缺连接信息：须配置 DB-API 模块及 connect 参数对象')
    return {'driver':driver,'params':params,'adapter':env.get('AIDP_SQL_VERIFY_EXECUTOR','')}


class DbapiExecutor:
    """内置 sqlite3 快照适配器；其它方言须提供完整 snapshot 适配，未装不连库。"""
    def __init__(self,env=None):
        binding=connection_binding(env)
        self.driver=binding['driver'];self.mask=make_masker(binding['params'])
        try:module=importlib.import_module(self.driver)
        except ImportError:raise ExecutorError('未安装数据库驱动模块；本脚本不内置驱动，部署前须验证') from None
        if self.driver!='sqlite3':raise ExecutorError('当前驱动缺方言快照适配器：设置 AIDP_SQL_VERIFY_EXECUTOR，未执行（部署前须验证）')
        params=binding['params']
        db=params.get('database')
        if not db or db==':memory:' or params.get('uri') or not Path(db).is_file():
            raise ExecutorError('参照库须为已存在的 sqlite3 数据库文件，不创建新库')
        try:
            self.conn=module.connect(**params)
            self.conn.isolation_level='DEFERRED'
        except Exception:raise ExecutorError('连接参照库失败，连接参数与异常正文不输出') from None

    def execute(self,sql):
        cur=self.conn.cursor()
        try:
            cur.execute(sql)
            return {'rowcount':cur.rowcount,'rows':len(cur.fetchall()) if cur.description else 0}
        finally:cur.close()

    def snapshot(self):
        schema=self.conn.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name').fetchall()
        data={}
        for kind,name,_table,_sql in schema:
            if kind=='table':
                rows=self.conn.execute('SELECT * FROM "'+name.replace('"','""')+'"').fetchall()
                data[name]=sorted(digest(row) for row in rows)
        return digest([schema,data])

    def expected_error(self,exc):
        # sqlite3 不支持 DROP CONSTRAINT，因此没有可忽略的“约束不存在”错误码。
        return False

    def rollback(self):self.conn.rollback()
    def close(self):self.conn.close()


_EXECUTORS={'dbapi':DbapiExecutor}


def register_executor(name,factory):
    """工厂返回 execute、snapshot、rollback、close、expected_error 执行器；expected_error 只认确切驱动码。"""
    _EXECUTORS[name]=factory


def execution_binding(root,version,scope):
    if scope not in ('增量','全量'):raise ValueError('run 必须显式选择单轨，不能叠加')
    files=version_scripts(root,version,scope)
    if not files:raise ValueError('所选轨没有正向 SQL 文件')
    return {'version':version,'scope':scope,'connection_sha256':digest(connection_binding()),
            'files':{str(p.relative_to(Path(root).resolve())):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}


def authorize(args):
    """沿现有任务修订机制记录用户授权，绑定单轨脚本与参照库；本操作不连库。"""
    import entry_context
    import execution_policy
    root=Path(args.root).resolve()
    binding=execution_binding(root,args.version,args.scope)
    current=entry_context.load_context(root,args.execution_context)
    source={'kind':'user-text','request_id':args.request_id,'text':args.text,'sql_verify':binding,
            'reference_name':args.reference_name}
    execution_policy.validate_source(source)
    result=entry_context.revise_context(root,args.execution_context,additional_grants=['migration-rehearsal'],authorization_source=source)
    aidp_config.record_sql_verify_authorization(str(root),args.request_id,args.text)
    print(json.dumps({'authorized':True,'task_id':result['context']['task_id'],
                      'revision':result['context']['revision'],'reference':args.reference_name,'scope':args.scope},ensure_ascii=False))
    return 0


def require_authorization(root,context,version,scope):
    import execution_policy
    current=execution_policy.require_action(context,'migration-rehearsal')
    if Path(current['root']).resolve()!=Path(root).resolve():raise ValueError('执行上下文不属于当前项目')
    binding=execution_binding(root,version,scope)
    state=aidp_config.sql_verify(str(root))
    if state['status']!='ready':raise ValueError('未开启或没有有效配置授权记录')
    source=state['source']
    grants=[s for s in current['authorization_source'] if s.get('sql_verify')==binding
            and s.get('request_id')==source.get('request_id') and s.get('text')==source.get('text')
            and 'migration-rehearsal' in s.get('actions',[])]
    if not grants:raise ValueError('缺少绑定当前参照库/版本/单轨/脚本哈希的任务授权；须重新确认并记录')
    return current


def run_statements(files_split,executor,recheck=None):
    """异常/状态变化立即停止，汇总保留未执行数；不输出驱动异常全文。"""
    total=sum(fs['total'] for fs in files_split)
    details=[];stopped=False
    for fs in files_split:
        if stopped:break
        for st in fs['statements']:
            row={'file':Path(fs['file']).name,'index':st['index'],'line':st['start_line'],'kind':st['kind'],'executed':False}
            try:
                if recheck:recheck()
                before=executor.snapshot()
                try:
                    row['executed']=True
                    result=executor.execute(st['text']) or {}
                except Exception as exc:
                    executor.rollback()
                    if st.get('expected_missing') and getattr(executor,'expected_error',lambda e:False)(exc) and executor.snapshot()==before:
                        row['status']='expected_error'
                    else:
                        row['status']='unexpected_error';row['error']='驱动执行失败（异常正文已隐去；权限/网络/语法错误不可忽略）'
                        stopped=True
                else:
                    after=executor.snapshot()
                    changed=before!=after
                    conflict=st.get('expect_zero') and result.get('rows',0)>0
                    executor.rollback()
                    row.update(rows=result.get('rows',0),changed=changed)
                    if changed or conflict:
                        row['status']='unexpected_error';row['error']='检测到状态变化或核对查询非零行；DDL 可能已提交，须人工核对'
                        stopped=True
                    else:row['status']='ok'
            except Exception:
                row['status']='unexpected_error';row['error']='授权重验、状态快照或回滚失败，停止；未确认状态，部署前须验证'
                stopped=True
            details.append(row)
            if stopped:break
    executed=sum(bool(d['executed']) for d in details)
    summary={'total':total,'executed':executed,'success':sum(d['status']=='ok' for d in details),
             'expected_errors':sum(d['status']=='expected_error' for d in details),
             'unexpected_errors':sum(d['status']=='unexpected_error' for d in details),
             'not_executed':total-executed}
    return details,summary


def note_line(summary,executed_at=None,scope=None,files=None):
    if summary is None:return NOT_RUN_LINE
    at=executed_at or datetime.datetime.now(datetime.timezone.utc).isoformat()
    return ('- SQL 逐条验证：已执行（语句总数 {total}，成功 {success}，预期内报错 {expected_errors}，意外报错 {unexpected_errors}；'
            '实际执行 {executed}，未执行 {not_executed}；轨道 {scope}；脚本指纹 {fingerprint}；{at}）').format(
                **summary,scope=scope or '未声明',fingerprint=digest(files or {}),at=at)


def write_note(root,version,line):
    path=Path(root)/'docs/deployment'/version/'sql/全量/建表说明.md'
    if not path.is_file():return None
    text=path.read_text(encoding='utf-8')
    text=NOTE_LINE_RE.sub(lambda m:line,text,count=1) if NOTE_LINE_RE.search(text) else text.rstrip()+'\n\n## '+NOTE_HEADING+'\n\n'+line+'\n'
    path.write_text(text,encoding='utf-8');return path


def cmd_run(args):
    root=Path(args.root).resolve()
    def not_run(reason):
        if args.write_note:write_note(root,args.version,NOT_RUN_LINE)
        print(json.dumps({'executed':False,'reason':reason,'note':NOT_RUN_LINE},ensure_ascii=False))
        return 3
    state=aidp_config.sql_verify(str(root))
    if state['status']!='ready':return not_run('未开启或没有用户授权记录')
    if not args.execution_context:return not_run('缺执行上下文；配置开启不等于参照库执行授权')
    try:
        context=require_authorization(root,args.execution_context,args.version,args.scope)
        parts=[split_file(p) for p in version_scripts(root,args.version,args.scope)]
        binding=execution_binding(root,args.version,args.scope)
        if {str(Path(p['file']).relative_to(root)):p['sha256'] for p in parts} != binding['files']:
            raise ValueError('加载脚本期间文件发生变化')
        if any(not p['plain'] for p in parts):raise ValueError('含块、独占 / 或缺终止分号，拒绝逐条执行')
        for fs in parts:
            for i,st in enumerate(fs['statements']):
                if re.match(r'^(COMMIT|ROLLBACK|BEGIN|START|SET|CALL|EXEC|GRANT|REVOKE|ATTACH|DETACH|PRAGMA)\b',sql_split.mask_sql(st['text']).strip(),re.I):
                    raise ValueError('脚本含事务/会话/调用控制语句，拒绝执行')
                if st.get('expected_missing') and any(x['kind']!='drop_constraint' for x in fs['statements'][i:]):
                    raise ValueError('预期错误语句必须放末尾')
        factory=_EXECUTORS[args.executor]
        adapter=os.environ.get('AIDP_SQL_VERIFY_EXECUTOR','')
        if adapter:
            module,name=adapter.split(':',1);factory=getattr(importlib.import_module(module),name)
        executor=factory()
        # 在任何写操作之前证明适配器具有可用快照。
        try:executor.snapshot()
        except Exception:
            executor.close();raise ExecutorError('执行器没有可用的状态快照，未执行') from None
    except ExecutorError as exc:
        return not_run(str(exc))
    except (ValueError,OSError,ImportError,KeyError,AttributeError):
        return not_run('授权、脚本或执行环境未就绪；缺驱动/适配器时未执行，请检查配置及任务授权')
    try:
        details,summary=run_statements(parts,executor,lambda:require_authorization(root,context,args.version,args.scope))
    finally:executor.close()
    line=note_line(summary,scope=args.scope,files=binding['files'])
    if args.write_note:write_note(root,args.version,line)
    print(json.dumps({'executed':bool(summary['executed']),'summary':summary,'details':details,'note':line},ensure_ascii=False,indent=2))
    return 1 if summary['unexpected_errors'] else 0


def main(argv=None):
    ap=argparse.ArgumentParser(description='SQL 单轨参照库验证与离线统计')
    sub=ap.add_subparsers(dest='cmd')
    for p in (sub.add_parser('split'), sub.add_parser('count')):
        p.add_argument('paths',nargs='+');p.add_argument('--json',action='store_true')
    p=sub.add_parser('status');p.add_argument('--root',default='.')
    for name,p in (('run',sub.add_parser('run')),('authorize',sub.add_parser('authorize'))):
        p.add_argument('--version',required=True);p.add_argument('--scope',required=True,choices=['增量','全量'])
        p.add_argument('--root',default='.');p.add_argument('--execution-context',required=name=='authorize')
        if name=='run':
            p.add_argument('--executor',default='dbapi');p.add_argument('--write-note',action='store_true');p.add_argument('--json',action='store_true')
        else:
            p.add_argument('--request-id',required=True);p.add_argument('--text',required=True);p.add_argument('--reference-name',required=True)
    args=ap.parse_args(argv)
    try:
        if args.cmd=='authorize':return authorize(args)
        if args.cmd=='run':return cmd_run(args)
        if args.cmd=='status':
            state=aidp_config.sql_verify(args.root);print(json.dumps(state,ensure_ascii=False));return 0 if state['status']=='ready' else 3
        if args.cmd in ('split','count'):
            files=collect_files(args.paths)
            if not files:raise ValueError('没有 SQL 文件')
            if args.cmd=='split':
                rows=[split_file(f) for f in files]
                print(json.dumps({'files':rows,'total':sum(r['total'] for r in rows)},ensure_ascii=False,indent=2));return 0
            rows=[dict(file=str(f),**sql_split.count_replacements(f.read_text(encoding='utf-8'))) for f in files]
            print(json.dumps({'files':rows},ensure_ascii=False,indent=2))
            return int(any(r['declared'] is not None and r['declared']!=r['actual'] for r in rows))
    except (ValueError,OSError) as exc:
        print(str(exc),file=sys.stderr);return 2
    ap.print_help();return 2


if __name__=='__main__':sys.exit(main())
