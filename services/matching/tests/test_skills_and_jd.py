import numpy as np

from ascend_match import match_jd, parse_jd


def test_kernel_basic_properties(graph):
    assert np.allclose(np.diag(graph.K), 1.0)
    assert graph.K.min() >= 0 and graph.K.max() <= 1
    assert graph.sim("react", "nextjs") > graph.sim("react", "pytorch")
    # asymmetric: knowing Next.js implies React more than React implies Next.js
    assert graph.sim("nextjs", "react") >= graph.sim("react", "nextjs")
    # prerequisite implication: knowing React implies JavaScript strongly
    assert graph.sim("react", "javascript") >= 0.75


def test_multi_hop_decays(graph):
    one_hop = graph.sim("nextjs", "react")
    two_hop = graph.sim("nextjs", "javascript")
    assert 0 < two_hop < one_hop


def test_embeddings_cluster_by_category(graph):
    E = graph.embeddings(16)
    i = graph.idx
    assert E[i["pytorch"]] @ E[i["tensorflow"]] > E[i["pytorch"]] @ E[i["figma"]]


def test_extraction_boundaries(extractor):
    found = extractor.extract("Built with C++, Node.js and ReactJS. Reactive systems. HTML/CSS. k8s")
    assert {"cpp", "nodejs", "react", "html", "css", "kubernetes"} <= set(found)
    assert "javascript" not in found            # 'js' inside 'Node.js' must not match separately


JD = """Frontend Engineer
About the role:
You will build our dashboard in React and TypeScript.
Requirements:
- Strong React and TypeScript
- Must know Docker
- REST APIs
Nice to have:
- AWS, Kubernetes
"""


def test_parse_jd_weights_and_must(extractor):
    reqs = {r.skill: r for r in parse_jd(JD, extractor)}
    assert reqs["react"].must and reqs["docker"].must
    assert not reqs["aws"].must
    assert reqs["react"].weight > reqs["aws"].weight


def test_match_ranks_fit_and_must_gate(graph, extractor):
    reqs = parse_jd(JD, extractor)
    good = match_jd({"react": 0.9, "typescript": 0.8, "docker": 0.7, "rest_api": 0.7}, reqs, graph)
    no_docker = match_jd({"react": 0.9, "typescript": 0.8, "rest_api": 0.7}, reqs, graph)
    python_dev = match_jd({"python": 0.9, "django": 0.8}, reqs, graph)
    assert good.score > no_docker.score > python_dev.score
    assert no_docker.must_gate < good.must_gate


def test_graph_gives_partial_credit(graph, extractor):
    reqs = parse_jd(JD, extractor)
    vue_dev = match_jd({"vue": 0.9, "javascript": 0.9}, reqs, graph)
    nothing = match_jd({"figma": 0.9}, reqs, graph)
    react_cover = dict((s, c) for s, _, c, _ in vue_dev.per_skill)["react"]
    assert 0.3 < react_cover < 0.9 and vue_dev.score > nothing.score


def test_gap_analysis_has_roi_and_paths(graph, extractor):
    reqs = parse_jd(JD, extractor)
    res = match_jd({"javascript": 0.9, "html": 0.8, "linux": 0.7}, reqs, graph)
    gaps = {g.skill: g for g in res.gaps}
    assert "docker" in gaps and "react" in gaps
    # Docker path should start from the known prerequisite Linux
    assert [s.skill for s in gaps["docker"].path] == ["linux", "docker"]
    assert gaps["docker"].path[0].known
    rois = [g.roi for g in res.gaps]
    assert rois == sorted(rois, reverse=True)
