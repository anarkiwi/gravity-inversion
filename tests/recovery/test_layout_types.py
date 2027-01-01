"""Type inference checks on synthetic address maps and arbitrary bindings."""

from sidlifter.recovery.layout_types import infer


def test_packed_views():
    """Separate packed byte offsets from unpacked virtual addresses."""
    header = """#define bank_ORG 0x1000
#define bank_LEN 32
#define CGEN_STORAGE \\
    uint8_t bank[bank_LEN] = {bank_INIT};
#define alias (bank + 2)
#define alias_ORG 0x2000
#define payload_ORG 0x200B
#define payload_LEN 4
#define renamed ((uint8_t *)(alias + (payload_ORG - alias_ORG)))
#define typed_ORG 0x2019
#define typed_LEN 2
#define typed ((const uint8_t *)(bank + 4))
#define unknown ((const uint8_t *)(bank + 7))
"""
    data = infer(
        """CGEN_STORAGE
uint8_t sample(uint8_t index) {
    renamed[index]=unknown[0];
    return (int8_t)typed[index] < 0 ? alias[index] : bank[0];
}
""",
        header,
    )
    assert data["bank"]["count"] == 32
    assert data["alias"]["writable"]
    assert data["renamed"] == {
        "kind": "view",
        "type": "uint8_t",
        "count": 4,
        "origin": 0x200B,
        "base": "alias",
        "offset": 11,
        "writable": True,
    }
    assert data["typed"]["origin"] == 0x2019
    assert data["typed"]["offset"] == 4
    assert not data["typed"]["writable"]
    assert data["typed"]["signed"]
    assert data["unknown"]["origin"] is None
    assert data["unknown"]["count"] is None


def test_bounds_and_scopes():
    """Use declarations and avoid mixing local and global names."""
    data = infer(
        """
static const uint16_t deltas[] = {0, 5, 9};
uint8_t index, flags, unused, scratch;
uint8_t values[3] = {0};
static const uint8_t excluded[] = {CGEN_MAP};
struct unused_type irrelevant;
void update(uint8_t *scratch) {
    {uint8_t values[2]; uint8_t flags; flags=(int8_t)values[0];}
    values[0]=deltas[index]+flags+WIDTH+SMALL+CGEN_DEBUG;
    *scratch=excluded[0];
}
""",
        """#define WIDTH 0x100
#define SMALL 1
#define CGEN_DEBUG 1
""",
    )
    assert set(data) == {"deltas", "index", "flags", "values", "WIDTH", "SMALL"}
    assert data["deltas"]["type"] == "uint16_t"
    assert data["deltas"]["count"] == 3 and not data["deltas"]["writable"]
    assert data["flags"]["kind"] == "scalar"
    assert data["values"]["count"] == 3 and "signed" not in data["values"]
    assert data["WIDTH"]["type"] == "uint16_t"
    assert data["SMALL"]["type"] == "uint8_t"


def test_promoted():
    """Derive scalar addresses from dispatcher semantics, independent of spelling."""
    data = infer(
        """
uint8_t current;
uint8_t *cell(uint16_t pos){
    switch ((uint16_t)(pos - CODE_ORG)) {
      case 0x21: return &current;
    }
    return 0;
}
""",
        "#define CODE_ORG 0xFFF0\n",
    )
    assert data["current"]["origin"] == 0x11


def test_reject_conflicts():
    """Do not invent storage for circular or inconsistent pointer aliases."""
    assert not infer(
        "int f(void){return slot[3]+bad[0];}",
        """#define slot (other + 1)
#define other (slot + 2)
#define bad ((uint8_t *)(block + (bad_ORG - unrelated_ORG)))
""",
    )
