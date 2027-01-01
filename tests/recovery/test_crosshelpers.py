"""Synthetic cross-function state traversal."""

from tree_sitter import Language, Parser
import tree_sitter_c
import pytest
from sidlifter.recovery.crosshelpers import analyze


def scan(helpers, caller):
    """Analyze a pair of direct C functions."""
    parser = Parser(Language(tree_sitter_c.language()))
    source = f"""unsigned pos[3], nested[3], table[256];
void update(int lane) {{ {helpers} }}
void tick(int i) {{ {caller} }}"""
    tree = parser.parse(source.encode())
    assert not tree.root_node.has_error
    return analyze(tree.root_node)


def test_nested():
    """A helper advances a lane and resets its nested reader."""
    (row,) = scan(
        "nested[lane]=0; int x=pos[lane]; pos[lane]=x+4;",
        "int a=(3<<8)|pos[i]; if(table[(unsigned)a] && table[nested[i]]) update(i);",
    )
    assert row == {
        "cell": "pos[i]",
        "function": "tick",
        "line": 3,
        "helpers": [
            {
                "function": "update",
                "line": 2,
                "call": 3,
                "stride": 4,
                "resets": [{"cell": "nested[i]", "line": 2}],
            }
        ],
    }


@pytest.mark.parametrize(
    "stmt, stride",
    [
        ("++pos[lane]", 1),
        ("pos[lane]--", -1),
        ("pos[lane]-=2", -2),
        ("pos[lane]=pos[lane]+0x10", 16),
    ],
)
def test_signed(stmt, stride):
    """Read the signed step from the destination and constant."""
    (row,) = scan(stmt + ";", "int x=table[pos[i]]; update(i);")
    assert row["helpers"][0]["stride"] == stride


@pytest.mark.parametrize(
    "stmt",
    [
        "pos[lane]=nested[lane]+1",
        "pos[lane]=pos[lane]*2",
        "pos[lane]=pos[lane]+lane",
        "pos[lane]^=1",
        "pos[lane]=0",
        "pos[lane]=4",
        "pos[lane]+=1u",
        "int v=pos[lane]; nested[lane]=0; pos[lane]=v+1",
        "lane++; ++pos[lane]",
        "if(lane) ++pos[lane]",
        "update(lane); ++pos[lane]",
    ],
)
def test_unknown_step(stmt):
    """Exclude non-additive, guarded and unstable steps."""
    assert not scan(stmt + ";", "int x=table[pos[i]]; update(i);")


@pytest.mark.parametrize(
    "body",
    [
        "update(i); int x=table[pos[i]];",
        "int x=table[pos[i]]; update(i+1);",
        "int x=table[pos[i]]; i++; update(i);",
        "int x=table[pos[i]]; pos[i]=0; update(i);",
        "table[pos[i]]=0; update(i);",
        "int x=pos[i]; x=1; int y=table[x]; update(i);",
    ],
)
def test_missing_witness(body):
    """Reject a mismatched lane, intervening store or absent prior read."""
    assert not scan("++pos[lane];", body)
