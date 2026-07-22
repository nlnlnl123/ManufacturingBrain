"""
Neo4j 初始化脚本执行器 - 分批执行避免死锁

用法: python init_neo4j.py
"""

import os
import re
import time
import sys
import urllib.request
import urllib.error
import base64
from pathlib import Path

NEO4J_HTTP = "http://localhost:7474"
NEO4J_USER = "neo4j"
NEO4J_PASS = "devpassword"

CYPHER_FILE = Path(__file__).parent / "neo4j" / "01-init-graph.cypher"


def split_cypher_statements(text: str):
    """按空行切分 Cypher 脚本为独立语句

    关键规则：每个空行分隔的块是一条完整语句。
    不再按关键字二次切分，因为 MATCH+MERGE 组合必须在同一条语句中执行。
    """
    # 移除单行注释
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        lines.append(line)

    # 按空行分块（脚本中每个逻辑块之间有空行）
    statements = []
    current = []
    for line in lines:
        if line.strip() == "":
            if current:
                stmt = "\n".join(current).strip().rstrip(";")
                if stmt:
                    statements.append(stmt)
                current = []
        else:
            current.append(line)
    if current:
        stmt = "\n".join(current).strip().rstrip(";")
        if stmt:
            statements.append(stmt)

    return statements


def run_statement(stmt: str, retries=3) -> tuple[bool, str]:
    """通过 HTTP API 执行单条 Cypher 语句"""
    url = f"{NEO4J_HTTP}/db/neo4j/tx/commit"
    payload = '{"statements":[{"statement":%s}]}' % (
        __import__("json").dumps(stmt, ensure_ascii=False)
    )
    auth = base64.b64encode(f"{NEO4J_USER}:{NEO4J_PASS}".encode()).decode()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Basic {auth}",
    }

    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=payload.encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
            import json
            data = json.loads(body)
            if data.get("errors"):
                err = data["errors"][0]
                # Lock-related errors are transient, retry
                if "Lock" in err.get("message", "") or "forseti" in err.get("message", "").lower():
                    if attempt < retries - 1:
                        time.sleep(2 + attempt * 2)
                        continue
                return False, f"{err.get('code','')}: {err.get('message','')}"
            return True, "ok"
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if attempt < retries - 1 and ("lock" in body.lower() or "409" in str(e.code)):
                time.sleep(2 + attempt * 2)
                continue
            return False, f"HTTP {e.code}: {body[:200]}"
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(2)
                continue
            return False, str(e)
    return False, "max retries exceeded"


def main():
    if not CYPHER_FILE.exists():
        print(f"❌ 未找到脚本: {CYPHER_FILE}")
        sys.exit(1)

    print(f"📖 读取脚本: {CYPHER_FILE}")
    text = CYPHER_FILE.read_text(encoding="utf-8")
    stmts = split_cypher_statements(text)
    print(f"📊 共切分出 {len(stmts)} 条语句")

    # 分类语句
    constraints = [s for s in stmts if "CREATE CONSTRAINT" in s or "CREATE INDEX" in s]
    creates = [s for s in stmts if s not in constraints and "RETURN" not in s.split("\n")[-1]]
    returns = [s for s in stmts if "RETURN" in s.split("\n")[-1]]

    print(f"   - 约束/索引: {len(constraints)}")
    print(f"   - 创建语句: {len(creates)}")
    print(f"   - 返回语句: {len(returns)}")
    print()

    success = 0
    failed = 0

    # 先清空数据库（确保幂等）
    print("🗑️  清空数据库（确保幂等性）...")
    for s in ["MATCH (n) DETACH DELETE n"]:
        ok, msg = run_statement(s)
        if not ok:
            print(f"   ⚠ 清空失败: {msg}")
        else:
            print(f"   ✓ 清空成功")

    # 执行约束
    print("\n🔧 创建约束...")
    for i, s in enumerate(constraints, 1):
        ok, msg = run_statement(s)
        prefix = "✓" if ok else "✗"
        line1 = s.split("\n")[0][:80]
        print(f"   {prefix} [{i}/{len(constraints)}] {line1}")
        if ok:
            success += 1
        else:
            failed += 1
            print(f"     错误: {msg}")

    # 执行创建语句（关键部分 - 串行执行避免死锁）
    print(f"\n📦 执行创建语句 ({len(creates)}条)...")
    for i, s in enumerate(creates, 1):
        ok, msg = run_statement(s)
        prefix = "✓" if ok else "✗"
        line1 = s.split("\n")[0][:60]
        print(f"   {prefix} [{i}/{len(creates)}] {line1}...")
        if ok:
            success += 1
        else:
            failed += 1
            print(f"     错误: {msg[:150]}")

    # 执行返回语句
    print(f"\n📊 查询结果...")
    for s in returns:
        ok, msg = run_statement(s)
        prefix = "✓" if ok else "✗"
        print(f"   {prefix} {s[:60]}")
        if ok:
            success += 1
        else:
            failed += 1
            print(f"     错误: {msg}")

    print(f"\n{'='*60}")
    print(f"📈 总结: ✓{success} ✗{failed} 总{success+failed}")
    if failed == 0:
        print("🎉 Neo4j 知识图谱初始化成功！")
        sys.exit(0)
    else:
        print(f"⚠️  有 {failed} 条失败")
        sys.exit(1)


if __name__ == "__main__":
    main()