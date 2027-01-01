"""Partial order of straight-line transitions under the generated C memory model."""

from sidlifter import (
    cflow,
    costs,
    machineorder,
)


def test_order(tmp_path):
    """Extract flow, anti and output edges, cutting the graph at opaque operations."""
    path = tmp_path / "state.c"
    code = """
    #define K 7
    unsigned char a,b,c,d,x[3],*p;
    volatile unsigned char io;
    int read_port(void);
    void play(void) {
        a=b; c=b; d=a; b=1; x[b]=2; x[c]=3;
        if (d) { c=4; }
        b=2; a=x[c]; b=io; b=K; b=read_port(); *p=1; a=b++;
        p[0]=3; c++; c=1;
    }
    """
    path.write_text(code, encoding="ascii")
    unit = cflow.Unit(code, costs.ast(path, [], cc="clang"), {})
    stmts = unit.body("play")["inner"]
    result = machineorder.order(
        unit, [(n, str(i)) for i, n in enumerate(stmts) if n["kind"] != "IfStmt"]
    )
    runs = result["runs"]
    assert len(runs) == 3
    first = runs[0]
    assert first["layers"] == [["0", "1"], ["2", "3"], ["4"], ["5"]]
    assert first["edges"] == [
        ["0", "2", ["a"]],
        ["0", "3", ["b"]],
        ["1", "3", ["b"]],
        ["1", "5", ["c"]],
        ["3", "4", ["b"]],
        ["4", "5", ["x"]],
    ]
    assert runs[1]["layers"] == [["7"]]
    assert runs[2]["layers"] == [["15"], ["16"]]
    assert result["barriers"] == {
        "8": "indirect or indexed read",
        "9": "ordered access",
        "10": "macro expansion",
        "11": "call",
        "12": "indirect store",
        "13": "nested update",
        "14": "indirect store",
    }


def test_commuting_stores(tmp_path):
    """Stable site IDs give the same normal form under independent swaps."""
    path = tmp_path / "swap.c"

    def form(ops):
        code = "int a,b,c; void play(void) {" + "".join(ops.values()) + "}"
        path.write_text(code, encoding="ascii")
        unit = cflow.Unit(code, costs.ast(path, [], cc="clang"), {})
        return machineorder.order(unit, zip(unit.body("play")["inner"], ops))

    before = form({"x": "a++;", "y": "b--;", "z": "c=a+b;"})
    assert before == form({"y": "b--;", "x": "a++;", "z": "c=a+b;"})
    assert before != form({"x": "a++;", "z": "c=a+b;", "y": "b--;"})
