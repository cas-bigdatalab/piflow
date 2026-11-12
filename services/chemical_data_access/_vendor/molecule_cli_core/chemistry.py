"""Chemical semantics shared by import, queries, and analysis."""
from __future__ import annotations

from rdkit import Chem, rdBase
from rdkit.Chem import Crippen, Descriptors, Lipinski, rdMolDescriptors, rdFingerprintGenerator
from rdkit.Chem.MolStandardize import rdMolStandardize

from .models import PatternInfo, Preprocessing


PATTERNS = [
    PatternInfo(id="benzene_ring", aliases=["苯环", "benzene", "phenyl ring"], smarts="c1ccccc1", definition="六个芳香碳构成的六元环，包括稠环中的该子结构。"),
    PatternInfo(id="carboxyl", aliases=["羧基", "carboxyl group"], smarts="[CX3](=[OX1])[$([OX2H1]),$([OX1-])]", definition="中性羧酸或羧酸根，排除酯和酰胺。"),
    PatternInfo(id="carboxylic_acid", aliases=["羧酸", "中性羧酸", "carboxylic acid"], smarts="[CX3](=[OX1])[OX2H1]", definition="中性 -C(=O)OH。"),
    PatternInfo(id="carboxylate", aliases=["羧酸根", "carboxylate"], smarts="[CX3](=[OX1])[OX1-]", definition="-C(=O)O-，不依赖对离子。"),
    PatternInfo(id="ester", aliases=["酯", "ester"], smarts="[CX3;H1,$([CX3]-[#6])](=[OX1])[OX2H0][#6]", definition="羧酸酯，包括甲酸酯；不包括碳酸酯和氨基甲酸酯。"),
    PatternInfo(id="amide", aliases=["酰胺", "amide"], smarts="[CX3](=[OX1])[NX3]", definition="含 C(=O)-N 的中性酰胺氮子结构，包括内酰胺及尿素。"),
    PatternInfo(id="hydroxyl", aliases=["羟基", "hydroxyl", "hydroxy"], smarts="[OX2H1][#6]", definition="连接碳的 O-H，包括醇、酚和羧酸羟基；不包括水。"),
    PatternInfo(id="nitro", aliases=["硝基", "nitro"], smarts="[NX3+](=[OX1])[OX1-]", definition="RDKit 规范电荷形式的硝基。"),
    PatternInfo(id="cyano", aliases=["氰基", "cyano", "nitrile"], smarts="[CX2]#[NX1]", definition="C≡N 子结构，包括氰化物；不包括异腈。"),
    PatternInfo(id="halogen", aliases=["卤素", "halogen"], smarts="[F,Cl,Br,I]", definition="氟、氯、溴或碘原子，包括离子片段。"),
]
_BY_NAME = {name.casefold(): p for p in PATTERNS for name in [p.id, *p.aliases]}


def list_patterns(keyword: str = "") -> list[PatternInfo]:
    word = keyword.strip().casefold()
    return [p.model_copy(deep=True) for p in PATTERNS if word in " ".join([p.id, *p.aliases, p.definition]).casefold()]


def pattern_smarts(fmt: str, value: str) -> str:
    if fmt == "motif":
        p = _BY_NAME.get(value.strip().casefold())
        if p is None:
            raise ValueError(f"Unknown motif: {value!r}; run patterns --keyword or provide SMARTS")
        return p.smarts
    return value


def parse_pattern(fmt: str, value: str) -> tuple[Chem.Mol, str]:
    smarts = pattern_smarts(fmt, value)
    with rdBase.BlockLogs():
        mol = Chem.MolFromSmarts(smarts)
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError(f"Invalid or empty SMARTS: {smarts!r}")
    return mol, smarts


def parse_molecule(value: str, fmt: str, config: Preprocessing) -> Chem.Mol:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Structure must be a nonempty string")
    with rdBase.BlockLogs():
        if fmt == "smiles":
            params = Chem.SmilesParserParams()
            params.parseName = False
            params.allowCXSMILES = False
            mol = Chem.MolFromSmiles(value.strip(), params)
        elif fmt == "inchi":
            mol = Chem.MolFromInchi(value.strip())
        else:
            raise ValueError(f"Unsupported molecule format: {fmt}")
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError(f"Invalid or empty {fmt.upper()} structure")
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    if config.strip_salts:
        mol = rdMolStandardize.LargestFragmentChooser(preferOrganic=True).choose(mol)
    if config.neutralize:
        mol = rdMolStandardize.Uncharger().uncharge(mol)
    if config.canonical_tautomer:
        mol = rdMolStandardize.TautomerEnumerator().Canonicalize(mol)
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return mol


def structure_key(mol: Chem.Mol, ignore_stereochemistry: bool = False) -> str:
    if ignore_stereochemistry:
        mol = Chem.Mol(mol)
        Chem.RemoveStereochemistry(mol)
    # isomericSmiles=False would also discard isotope information.
    return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)


def fingerprint_generator(include_chirality: bool = False):
    return rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024, countSimulation=False, includeChirality=include_chirality)


DESCRIPTORS = {
    "molecular_weight": Descriptors.MolWt,
    "logp": Crippen.MolLogP,
    "tpsa": rdMolDescriptors.CalcTPSA,
    "h_bond_donors": Lipinski.NumHDonors,
    "h_bond_acceptors": Lipinski.NumHAcceptors,
    "rotatable_bonds": Lipinski.NumRotatableBonds,
    "ring_count": rdMolDescriptors.CalcNumRings,
    "heavy_atom_count": Lipinski.HeavyAtomCount,
    "formal_charge": Chem.GetFormalCharge,
}

