#!/usr/bin/env python3
"""机验：校验锚点真实性、JSON 清单结构、值域、澄清引用与用例重复，并对用例数量给出提示。

用法：
  python3 verify_citation.py --docs <原文根> [--docs <根2>] \
      (--index <资源索引> | --tp <TP功能文件>... | --tc <TC功能文件>...) \
      [--clar <澄清表>] [--out citation-result*.json]

  --docs   原文检索根目录，可重复
  --index  scope/resources-index.md，验索引锚点
  --tp     TP 功能文件（output/tp/tp-{功能号}.json），可重复传本批多个功能
  --tc     TC 功能文件（output/tc/tc-{功能号}.json），可重复传本批多个功能；
           与 --tp 按文件名功能号配对做交叉校验，编号唯一性按文件内判定
  --clar   state/clarifications.md，校验 C 编号引用
  --out    仅作命令标识；传入时文件名须匹配 citation-result*.json，结果只打印到 stdout，不落盘

退出码：0 无失败 / 1 有失败 / 2 用法或致命错误。
输出字段：ok、summary、failures、warnings、entry_lines（功能文件→编号→条目行号，
新格式一条数据占一个物理行，供语义验与复检按行精准读取单条）。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib_citation import (
    anchors_of,
    broken_table_rows,
    check_anchor,
    json_table_with_lines,
    norm,
    parse_anchor_cell,
    parse_md_tables,
    table_fragment_count,
    table_with_columns,
)

TP_REQUIRED = ["AI测试点编号", "系统功能", "测试点", "类型", "测试维度", "所属小类", "用例展开重点", "依据类型", "备注"]
# 需求两列 headers 恒含，机验只校验列存在；列值来自 briefing 需求信息小节，不校验
TC_REQUIRED = ["AI用例编号", "系统", "系统功能", "测试点", "用例名称", "优先级", "用例类型", "测试方法", "前置条件", "测试数据", "测试步骤", "预期结果", "依据类型", "备注", "需求分组名称", "需求名称", "是否可入库", "是否删除"]
# 是否可入库/是否删除 为枚举列（是/否），本场景默认 是/否；机验只校验取值在枚举内，不锁固定值
TC_YESNO_COLS = ("是否可入库", "是否删除")
TC_YESNO = {"是", "否"}
# name 只要求非空字符串；建议写 业务功能编号-业务功能名称，无编号时只写功能名称
# 澄清台账公共列，新旧表头一致；编号列两种写法都接受（澄清编号/编号）
CLAR_REQUIRED = ["问题", "影响面", "选项", "答复", "状态"]
CLAR_ID_KEYS = ("澄清编号", "编号")
OUT_NAME = re.compile(r"^citation-result.*\.json$")
INDEX_ANCHOR_LINE = re.compile(r'^\s*[-*]\s*锚点\s*[:：]\s*(.+)$')
# 功能文件命名约定 tp-{功能号}.json / tc-{功能号}.json，取末段横线分隔的功能号作 TP↔TC 配对键
FUNC_TAG = re.compile(r"[-_]([^-_./\\]+)\.json$")


def file_tag(path):
    """从文件名提取功能号（tp-F01.json → F01）；不匹配时退回文件名主干，保证配对仍可用。"""
    base = os.path.basename(path)
    m = FUNC_TAG.search(base)
    return m.group(1) if m else os.path.splitext(base)[0]

# 测试维度 → 《测试维度定义》「2 测试维度明细」合法小类集（单值；维度-小类组合合法性机验依据）
TP_DIMENSIONS = {
    "基础功能": {"功能正确性", "字段校验", "业务规则", "异常与错误处理"},
    "业务流程": {"主流程", "分支流程", "状态流转", "流程衔接与回退"},
    "界面与体验（UI/UX）": {"布局与适配", "元素交互", "文案与多语言", "视觉与易用性"},
    "数据校验": {"数据正确性", "数据一致性", "数据隔离", "数据存储与持久化"},
    "权限控制": {"身份认证", "功能权限", "数据权限", "操作审计", "越权操作"},
    "接口 API 测试": {"接口契约", "参数校验", "业务逻辑", "异常处理"},
    "兼容性与多端": {"环境与设备", "多端同步"},
    "可靠性与稳定性": {"故障恢复", "健壮性"},
}
TP_TYPES = {"功能级", "场景级"}
# 维度名归一：剥掉尾部括号后缀后比对，短名（界面与体验）与全名（界面与体验（UI/UX））双向兼容
DIM_SUFFIX = re.compile(r"[（(][^（）()]*[)）]\s*$")


def dim_canon_key(dim):
    core = DIM_SUFFIX.sub("", (dim or "").strip()).strip()
    if not core:
        return None
    for key in TP_DIMENSIONS:
        if key == dim or DIM_SUFFIX.sub("", key).strip() == core:
            return key
    return None
# TC 优先级与用例类型枚举（test-case-workflow【字段要求】）
TC_PRIORITIES = {"高", "中", "低"}
TC_KINDS = {"流程用例", "功能用例"}
# 依据类型三值（TP/TC 统一）：原文依据=锚点直接支撑；澄清依据(C-编号)=用户澄清过缺失维度；补充条目=按理解或测试知识补且未走资料缺口澄清，对象仍须有原文锚点
BASIS_FIXED = {"原文依据", "补充条目"}
BASIS_CLAR = re.compile(r"^澄清依据\((C-\d+)\)$")

def load_rows(path, required, kind):
    if not path:
        return None, []
    if not os.path.isfile(path):
        fatal(["{} 文件不存在：{}".format(kind, path)])
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    if not text.strip():
        fatal(["{} 文件为空：{}".format(kind, path)])
    header, rows = table_with_columns(text, required)
    if header is None:
        fatal(["{} 表头缺少必需列，需要：{}".format(kind, "、".join(required))])
    warns = [
        {
            "record": "{} 表格第 {} 行".format(kind, ln),
            "reason": "表格行以 | 开头但未以 | 结尾——疑似单元格内真实换行打断行（该行已被解析跳过）；单元格内换行应使用 <br>",
        }
        for ln, _c in broken_table_rows(text)
    ]
    matched = sum(1 for h, _ in parse_md_tables(text) if all(col in h for col in required))
    frag = table_fragment_count(text)
    if frag > matched:
        warns.append(
            {
                "record": kind + " 表格结构",
                "reason": "文件解析出 {} 个表格片段，其中 {} 个含必需列——其余 {} 个片段的数据行未被读取（疑似断行后的孤立片段，应修复断行并整表重排）".format(frag, matched, frag - matched),
            }
        )
    return rows, warns


def load_json_rows(path, required, kind):
    """读取表格化 JSON 清单（TP/TC 产物），结构非法即致命错误；单元格值按 headers 还原为字典。
    返回 (条目字典数组, 条目行号列表)。"""
    if not path:
        return None, []
    if not os.path.isfile(path):
        fatal(["{} 文件不存在：{}".format(kind, path)])
    _name, headers, rows, marks, err = json_table_with_lines(path)
    if err:
        fatal(["{} {}：{}".format(kind, err, path)])
    missing = [c for c in required if c not in headers]
    if missing:
        fatal(["{} headers 缺少必需字段：{}".format(kind, "、".join(missing))])
    dict_rows = [dict(zip(headers, r)) for r in rows]
    return dict_rows, marks or []


def dup_field(value):
    """重复检测键值归一：列表按序拼接，字符串折叠空白。"""
    if isinstance(value, list):
        return norm("|".join(str(v) for v in value))
    return norm(value)


def fatal(messages):
    payload = {
        "ok": False,
        "summary": {"failures": 0, "warnings": 0, "fatal": True},
        "failures": [],
        "warnings": [],
        "fatal_messages": messages,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(2)


def load_index_anchors(path):
    if not path:
        return []
    if not os.path.isfile(path):
        fatal(["resources-index 文件不存在：{}".format(path)])
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    if not text.strip():
        fatal(["resources-index 文件为空：{}".format(path)])
    anchors = []
    for ln, line in enumerate(text.splitlines(), 1):
        m = INDEX_ANCHOR_LINE.match(line)
        if m:
            anchors.extend((ln, a) for a in anchors_of(m.group(1)))
    if not anchors:
        fatal(['resources-index 未解析到任何锚点：格式应为 `- 锚点：位置 => 摘抄`，每条锚点独占一行'])
    return anchors


def check_basis_type(row, record, clar_set, has_clar, failures, summary, counter_key):
    """依据类型三值校验（TP/TC 统一）：澄清引用形如 澄清依据(C-01)，括号内 C 编号须存在于澄清表。"""
    basis = (row.get("依据类型") or "").strip()
    m = BASIS_CLAR.match(basis)
    if m:
        if has_clar and m.group(1) not in clar_set:
            failures.append({"record": record, "field": "依据类型", "anchor": basis, "reason": "澄清编号 {} 在 clarifications.md 中不存在".format(m.group(1))})
        return
    if basis in BASIS_FIXED:
        if basis == "补充条目":
            summary[counter_key] += 1
        return
    failures.append({"record": record, "field": "依据类型", "anchor": basis or "(空)", "reason": "依据类型非法（仅 原文依据/澄清依据(C-编号)/补充条目，单值）"})


def check_remark_anchors(value, record, docs, failures, summary):
    anchors, format_error = parse_anchor_cell(value)
    if format_error:
        failures.append({"record": record, "field": "备注", "anchor": str(value), "reason": format_error})
        return
    if not anchors:
        failures.append({"record": record, "field": "备注", "anchor": "-", "reason": "备注锚点为空（每条 TP/TC 须有证明对象存在的原文锚点；补充条目同样不得虚构字段/功能）"})
        return
    for anchor in anchors:
        summary["checks"] += 1
        reason = check_anchor(anchor, docs)
        if reason:
            failures.append({"record": record, "field": "备注", "anchor": anchor, "reason": reason})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", action="append", required=True, help="原文检索根目录，可重复")
    ap.add_argument("--tp", action="append", help="TP 功能文件路径（tp-F{编号}.json），可重复")
    ap.add_argument("--tc", action="append", help="TC 功能文件路径（tc-F{编号}.json），可重复")
    ap.add_argument("--index", help="scope/resources-index.md 路径")
    ap.add_argument("--clar", help="state/clarifications.md 路径")
    ap.add_argument("--out", help="仅作命令标识；传入时文件名须匹配 citation-result*.json，结果只打印到 stdout，不落盘")
    args = ap.parse_args()

    if args.out and not OUT_NAME.match(os.path.basename(args.out)):
        fatal(["--out 文件名必须匹配 citation-result*.json，收到：{}".format(os.path.basename(args.out))])

    if not args.tp and not args.tc and not args.index:
        fatal(["至少提供 --tp / --tc / --index 之一"])

    docs = args.docs

    failures = []
    warnings = []
    summary = {"index_anchors": 0, "tp_rows": 0, "tc_rows": 0, "tp_methodology": 0, "tc_methodology": 0, "checks": 0, "failures": 0, "warnings": 0}

    # 功能标识 → {TP 编号: 条目信息}；编号按功能文件独立，跨文件重复合法
    tp_index = {}
    covered = set()  # 已有直属用例的 (功能标识, TP 编号)
    entry_lines = {}  # 功能文件名 → {编号: 条目行号}，供语义验按行读取

    if args.index:
        idx_anchors = load_index_anchors(args.index)
        summary["index_anchors"] = len(idx_anchors)
        for ln, a in idx_anchors:
            summary["checks"] += 1
            reason = check_anchor(a, docs)
            if reason:
                failures.append({"record": "resources-index L{}".format(ln), "field": "锚点", "anchor": a, "reason": reason})

    clar_set = set()
    has_clar = False
    if args.clar:
        crows, w = load_rows(args.clar, CLAR_REQUIRED, "clarifications")
        warnings.extend(w)
        if crows is not None:
            has_clar = True
            if crows and not any(k in crows[0] for k in CLAR_ID_KEYS):
                fatal(["clarifications 表头缺少必需列，需要：{}".format("或".join(CLAR_ID_KEYS))])
            for r in crows:
                cid = (r.get("澄清编号") or r.get("编号") or "").strip()
                if cid:
                    clar_set.add(cid)

    if args.tp:
        for path in args.tp:
            tag = file_tag(path)
            fname = os.path.basename(path)
            tp_rows, marks = load_json_rows(path, TP_REQUIRED, "TP清单")
            summary["tp_rows"] += len(tp_rows)
            entry_lines[fname] = {
                str(r.get("AI测试点编号", "")).strip(): ln
                for r, ln in zip(tp_rows, marks) if str(r.get("AI测试点编号", "")).strip()
            }
            idx = tp_index.setdefault(tag, {})
            seen = set()  # 编号唯一性按文件内判定，跨功能文件重复合法
            for r in tp_rows:
                tid = (r.get("AI测试点编号") or "").strip()
                record = "{} {}".format(fname, tid) if tid else "{} (空编号)".format(fname)
                if not re.fullmatch(r"TP-\d+", tid):
                    failures.append({"record": record, "field": "AI测试点编号", "anchor": "-", "reason": "AI测试点编号格式非法（应为 TP-数字）"})
                    continue
                if tid in seen:
                    failures.append({"record": record, "field": "AI测试点编号", "anchor": "-", "reason": "AI测试点编号在本文件内重复（文件内永久唯一，不得复用）"})
                    continue
                seen.add(tid)
                idx[tid] = {"name": (r.get("测试点") or "").strip(), "func": (r.get("系统功能") or "").strip(), "tc_count": 0, "record": record}
                check_remark_anchors(r.get("备注"), record, docs, failures, summary)
                check_basis_type(r, record, clar_set, has_clar, failures, summary, "tp_methodology")
                dim = (r.get("测试维度") or "").strip()
                sub = (r.get("所属小类") or "").strip()
                dim_key = dim_canon_key(dim)
                if dim_key is None:
                    failures.append({"record": record, "field": "测试维度", "anchor": dim or "(空)", "reason": "测试维度非法（合法值：{}；括号后缀可省略，单值）".format("、".join(sorted(TP_DIMENSIONS)))})
                elif not sub:
                    failures.append({"record": record, "field": "所属小类", "anchor": "(空)", "reason": "所属小类为空（须填写小类层，单值）"})
                elif sub not in TP_DIMENSIONS[dim_key]:
                    failures.append({"record": record, "field": "所属小类", "anchor": sub, "reason": "所属小类 {} 不属于测试维度 {} 的合法小类集（可选：{}）".format(sub, dim_key, "、".join(sorted(TP_DIMENSIONS[dim_key])))})
                tp_type = (r.get("类型") or "").strip()
                if tp_type not in TP_TYPES:
                    failures.append({"record": record, "field": "类型", "anchor": tp_type or "(空)", "reason": "类型非法（仅 功能级/场景级）"})

    if args.tc:
        # TC 关联校验依赖同功能标识的 TP 文件，缺对即用法错误
        if not args.tp:
            fatal(["TC 机验须同时传入对应 TP 功能文件（--tp）以校验关联与用例数量"])
        missing = sorted({file_tag(p) for p in args.tc} - set(tp_index))
        if missing:
            fatal(["以下 TC 文件缺少同功能标识的 TP 文件，请一并传入 --tp：{}".format("、".join(missing))])
        for path in args.tc:
            tag = file_tag(path)
            fname = os.path.basename(path)
            idx = tp_index[tag]
            tc_rows, marks = load_json_rows(path, TC_REQUIRED, "TC清单")
            summary["tc_rows"] += len(tc_rows)
            entry_lines[fname] = {
                str(r.get("AI用例编号", "")).strip(): ln
                for r, ln in zip(tc_rows, marks) if str(r.get("AI用例编号", "")).strip()
            }
            seen = set()  # 编号唯一性按文件内判定
            dup_map = {}  # (测试点, 数据, 步骤, 预期) → [编号]，四要素全同即重复
            for r in tc_rows:
                tcid = (r.get("AI用例编号") or "").strip()
                record = "{} {}".format(fname, tcid) if tcid else "{} (空编号)".format(fname)
                if not re.fullmatch(r"TC-\d+", tcid):
                    failures.append({"record": record, "field": "AI用例编号", "anchor": "-", "reason": "AI用例编号格式非法（应为 TC-数字）"})
                    continue
                if tcid in seen:
                    failures.append({"record": record, "field": "AI用例编号", "anchor": "-", "reason": "AI用例编号在本文件内重复（文件内永久唯一，不得复用）"})
                    continue
                seen.add(tcid)
                if not (r.get("系统") or "").strip():
                    failures.append({"record": record, "field": "系统", "anchor": "(空)", "reason": "系统为空（须填需求文档中该业务功能所属系统的中文名称）"})
                pri = (r.get("优先级") or "").strip()
                if pri not in TC_PRIORITIES:
                    failures.append({"record": record, "field": "优先级", "anchor": pri or "(空)", "reason": "优先级非法（仅 高/中/低，单值）"})
                kind = (r.get("用例类型") or "").strip()
                if kind not in TC_KINDS:
                    failures.append({"record": record, "field": "用例类型", "anchor": kind or "(空)", "reason": "用例类型非法（仅 流程用例/功能用例，单值）"})
                for col in TC_YESNO_COLS:
                    val = (r.get(col) or "").strip()
                    if val not in TC_YESNO:
                        failures.append({"record": record, "field": col, "anchor": val or "(空)", "reason": "{}须为枚举值 是/否".format(col)})
                ref_raw = (r.get("测试点") or "").strip()
                ref, _, name_seg = ref_raw.partition(" ")
                ref = ref.strip()
                name_seg = name_seg.strip()
                if not re.fullmatch(r"TP-\d+", ref):
                    failures.append({"record": record, "field": "测试点", "anchor": ref_raw or "(空)", "reason": "测试点编号段格式非法（应为 TP-数字，第一个空格分隔编号与名称）"})
                elif ref not in idx:
                    failures.append({"record": record, "field": "测试点", "anchor": ref, "reason": "测试点 {} 在功能 {} 的 TP 文件中不存在（TC 只能关联同功能 TP 文件内的编号）".format(ref, tag)})
                else:
                    entry = idx[ref]
                    covered.add((tag, ref))
                    entry["tc_count"] += 1
                    if not name_seg:
                        failures.append({"record": record, "field": "测试点", "anchor": ref_raw, "reason": "测试点缺名称段（应为 编号+名称 双信息，第一个空格分隔）"})
                    elif entry["name"] != name_seg:
                        failures.append({"record": record, "field": "测试点", "anchor": name_seg, "reason": "测试点名称段与 TP 文件中 {} 的测试点不一致".format(ref)})
                    sys_func = (r.get("系统功能") or "").strip()
                    if sys_func != entry["func"]:
                        failures.append({"record": record, "field": "系统功能", "anchor": sys_func, "reason": "系统功能与主 TP {} 的不一致".format(ref)})
                check_remark_anchors(r.get("备注"), record, docs, failures, summary)
                check_basis_type(r, record, clar_set, has_clar, failures, summary, "tc_methodology")
                if re.fullmatch(r"TP-\d+", ref):
                    dup_key = (ref, dup_field(r.get("测试数据")), dup_field(r.get("测试步骤")), dup_field(r.get("预期结果")))
                    dup_map.setdefault(dup_key, []).append(tcid)
            for _key, ids in sorted(dup_map.items()):
                if len(ids) > 1:
                    failures.append({
                        "record": "{} {}".format(fname, "、".join(ids)),
                        "field": "用例重复",
                        "anchor": _key[0],
                        "reason": "测试点/测试数据/测试步骤/预期结果四要素全同——保留一条，其余改为该 TP 独立分支（同值改名、伪边界等硬凑仍属语义检）",
                    })

    # 用例数量提示：M=0 提示补用例，0<M<2 提示复核覆盖，均不判 failures
    if args.tc:
        for tag in sorted(tp_index):
            for tid in sorted(tp_index[tag]):
                entry = tp_index[tag][tid]
                if (tag, tid) not in covered:
                    warnings.append({"record": entry["record"], "reason": "该测试点无直属用例，请复核用例覆盖是否全面"})
                elif 0 < entry["tc_count"] < 2:
                    warnings.append({"record": entry["record"], "reason": "该测试点直属用例仅 {} 条，请复核用例覆盖是否全面".format(entry["tc_count"])})

    summary["failures"] = len(failures)
    summary["warnings"] = len(warnings)
    payload = {"ok": not failures, "summary": summary, "failures": failures, "warnings": warnings, "entry_lines": entry_lines}

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    # --out 仅兼容既有命令；结果只打印，不落盘
    # if args.out:
    #     with open(args.out, "w", encoding="utf-8") as fh:
    #         fh.write(text + "\n")
    print(text)
    sys.exit(0 if not failures else 1)


if __name__ == "__main__":
    main()
