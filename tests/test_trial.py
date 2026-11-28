"""单句试接与正式记入复用的测试。

覆盖需求：
- 试接不入库，只留最近一次“有解”试接（无解不覆盖）；
- 正式记入角色/原文与试接一致且状态未变 -> 跳过求解沿用（reused_trial=true）；
- 听记 / 回听确认 / max_gap 生效改动、依据不同、重启后缓存空 -> 重算；
- 被退回的改动不影响复用；正式记入无解仍整笔退回；
- 多个台本的试接互不干扰。
"""

from app import trial_cache

DEMO = "demo"


def _trial(client, role, text):
    return client.post(f"/scripts/{DEMO}/trial", json={"role": role, "text": text})


def _heard(client, role, text):
    return client.post(f"/scripts/{DEMO}/heard", json={"role": role, "text": text})


def test_trial_does_not_persist_but_saves_solvable_result(client):
    r = _trial(client, "周朴园", "来人。")
    assert r.status_code == 200
    body = r.json()
    assert body["transient_extra_count"] == 1
    assert body["heard_count"] == 0            # 试接句不入库
    assert body["reused_trial"] is False
    assert body["reachable_line_nos"]["1"] == [1]

    # 库里仍无听记；留存中确实有一条该台本的有解试接
    assert client.get(f"/scripts/{DEMO}/query").json()["heard_count"] == 0
    entry = trial_cache.get_trial(DEMO)
    assert entry is not None
    assert (entry.role, entry.text) == ("周朴园", "来人。")
    assert entry.result.solvable is True


def test_commit_reuses_trial_without_recomputing(client, monkeypatch):
    _trial(client, "周朴园", "来人。")

    # 复用时不应再调用求解器：给 solve 打桩，被调用即测试失败
    import app.main as main_mod

    def boom(*_a, **_kw):
        raise AssertionError("状态未变且试接一致时不应重新求解")

    monkeypatch.setattr(main_mod, "solve", boom)
    r = _heard(client, "周朴园", "来人。")
    assert r.status_code == 201
    body = r.json()
    assert body["reused_trial"] is True
    assert body["heard_count"] == 1
    assert body["transient_extra_count"] == 0     # 已转为正式听记
    assert body["heard"][0] == {
        "seq": 1, "role": "周朴园", "text": "来人。", "pinned_line_no": None}
    assert body["reachable_line_nos"]["1"] == [1]
    assert body["candidates"][0]["next_line_no"] == 2
    # 复用后试接留存已清空
    assert trial_cache.get_trial(DEMO) is None


def test_reuse_result_equals_full_recompute(client):
    # 先重句试接（第 3、4 句两个落点），再复用记入，结果须与直接重算一致
    _heard(client, "周朴园", "来人。")
    _heard(client, "周蘩漪", "到！")
    r = _trial(client, "周朴园", "四凤，过来。")
    trial_body = r.json()
    assert trial_body["reachable_line_nos"]["3"] == [3, 4]

    r = _heard(client, "周朴园", "四凤，过来。")
    assert r.status_code == 201
    body = r.json()
    assert body["reused_trial"] is True
    # 与直接查询（重算路径）逐字段一致（reused_trial 除外）
    fresh = client.get(f"/scripts/{DEMO}/query").json()
    for key in ("solvable", "reason", "reachable_line_nos", "candidates",
                "heard", "heard_count", "max_gap"):
        assert body[key] == fresh[key]
    assert fresh["reused_trial"] is False


def test_unsolvable_trial_does_not_overwrite_saved_one(client):
    _trial(client, "周朴园", "来人。")           # 有解，留存
    # 台本中不存在的原文 -> 无解试接（409 语义由 solvable=false 表达，不写入）
    r = _trial(client, "周朴园", "这句台本里没有。")
    body = r.json()
    assert body["solvable"] is False
    assert body["heard_count"] == 0
    # 旧的有解试接仍在，随后同角色同原文记入仍可复用
    entry = trial_cache.get_trial(DEMO)
    assert (entry.role, entry.text) == ("周朴园", "来人。")
    r = _heard(client, "周朴园", "来人。")
    assert r.status_code == 201 and r.json()["reused_trial"] is True


def test_only_latest_solvable_trial_is_kept(client):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")               # 有解试接 A
    _trial(client, "周朴园", "四凤，过来。")       # 有解试接 B，覆盖 A
    entry = trial_cache.get_trial(DEMO)
    assert (entry.role, entry.text) == ("周朴园", "四凤，过来。")

    # 用 A 的内容记入：与留存（B）不一致，且无 B 的留存匹配 -> 走重算
    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201
    assert r.json()["reused_trial"] is False


def test_different_role_or_text_falls_back_to_recompute(client):
    _trial(client, "周朴园", "来人。")
    # 原文不同
    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201 and r.json()["reused_trial"] is False


def test_state_change_between_trial_and_commit_forces_recompute(client, monkeypatch):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")

    # 其间做一次已生效的回听确认（改变已提交状态摘要）
    pin = client.put(f"/scripts/{DEMO}/heard/1/pin", json={"line_no": 1})
    assert pin.status_code == 200

    import app.main as main_mod
    calls = {"n": 0}
    real_solve = main_mod.solve

    def counting_solve(*a, **kw):
        calls["n"] += 1
        return real_solve(*a, **kw)

    monkeypatch.setattr(main_mod, "solve", counting_solve)
    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201
    assert r.json()["reused_trial"] is False
    assert calls["n"] >= 1                       # 依据已变，确实重新求解


def test_max_gap_change_invalidates_trial(client):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")
    # max_gap 调整为另一个仍有解的值（5），属于生效改动
    r = client.patch(f"/scripts/{DEMO}/max-gap", json={"max_gap": 5})
    assert r.status_code == 200
    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201 and r.json()["reused_trial"] is False


def test_rejected_change_does_not_break_reuse(client):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")
    before = client.get(f"/scripts/{DEMO}/query").json()

    # 一次必然被退回的改动（无解新记），已提交状态保持不变
    bad = _heard(client, "鲁四凤", "老爷还有什么吩咐？")  # 跨度超 max_gap
    assert bad.status_code == 409
    after = client.get(f"/scripts/{DEMO}/query").json()
    assert after == before

    # 试接仍可复用
    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201 and r.json()["reused_trial"] is True


def test_unsolvable_commit_still_rolls_back_entirely(client):
    # 先有一条落在第 1 句的听记，再试跨度 1 -> 10（超 max_gap）的末句 -> 无解
    _heard(client, "周朴园", "来人。")
    r = _trial(client, "鲁四凤", "老爷还有什么吩咐？")
    assert r.json()["solvable"] is False
    before = client.get(f"/scripts/{DEMO}/query").json()

    r = _heard(client, "鲁四凤", "老爷还有什么吩咐？")
    assert r.status_code == 409
    assert r.json()["detail"]["rejected_operation"] == "add_heard"
    assert client.get(f"/scripts/{DEMO}/query").json() == before


def test_cache_cleared_after_restart_and_recompute_works(client):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")
    assert trial_cache.get_trial(DEMO) is not None

    # 模拟进程重启：内存缓存清空
    trial_cache.clear_all()
    assert trial_cache.get_trial(DEMO) is None

    r = _heard(client, "周蘩漪", "到！")
    assert r.status_code == 201
    assert r.json()["reused_trial"] is False      # 重启后按当时状态重算
    assert r.json()["reachable_line_nos"]["2"] == [2]


def test_trials_are_isolated_per_script(client):
    payload = {
        "id": "play2", "title": "自定义", "max_gap": 1,
        "lines": [
            {"line_no": 1, "role": "甲", "text": "你好。"},
            {"line_no": 2, "role": "乙", "text": "你好。"},
        ],
    }
    assert client.post("/scripts", json=payload).status_code == 201

    client.post(f"/scripts/{DEMO}/trial",
                json={"role": "周朴园", "text": "来人。"})
    client.post("/scripts/play2/trial",
                json={"role": "甲", "text": "你好。"})

    # 各台本只命中各自的试接
    r = client.post("/scripts/play2/heard",
                    json={"role": "甲", "text": "你好。"})
    assert r.status_code == 201 and r.json()["reused_trial"] is True
    # demo 的试接不受影响，仍可复用
    r = client.post(f"/scripts/{DEMO}/heard",
                    json={"role": "周朴园", "text": "来人。"})
    assert r.status_code == 201 and r.json()["reused_trial"] is True


def test_successful_commit_clears_trial_so_next_same_commit_recomputes(client):
    _heard(client, "周朴园", "来人。")
    _trial(client, "周蘩漪", "到！")
    r = _heard(client, "周蘩漪", "到！")
    assert r.json()["reused_trial"] is True
    # 留存已被消费；没有新试接时再记入只能重算
    r = _heard(client, "周朴园", "四凤，过来。")
    assert r.status_code == 201 and r.json()["reused_trial"] is False
