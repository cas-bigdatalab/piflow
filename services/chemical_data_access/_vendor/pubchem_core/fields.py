"""Official PUG REST property tags and Entrez Compound numeric field aliases."""

# property tag: (Entrez alias, integer-valued, units)
FILTER_FIELDS = {
    "MolecularWeight": ("MW", False, "g/mol"),
    "ExactMass": ("EMAS", False, "Da"),
    "MonoisotopicMass": ("MMAS", False, "Da"),
    "XLogP": ("LOGP", False, "dimensionless"),
    "TPSA": ("TPSA", False, "angstrom^2"),
    "Complexity": ("CPLX", False, "dimensionless"),
    "Charge": ("TFC", True, "elementary charge"),
    "HBondDonorCount": ("HBDC", True, "count"),
    "HBondAcceptorCount": ("HBAC", True, "count"),
    "RotatableBondCount": ("RBC", True, "count"),
    "HeavyAtomCount": ("HAC", True, "count"),
    "IsotopeAtomCount": ("IAC", True, "count"),
    "CovalentUnitCount": ("CUC", True, "count"),
    "AtomStereoCount": ("ACC", True, "count"),
    "DefinedAtomStereoCount": ("ACDC", True, "count"),
    "UndefinedAtomStereoCount": ("ACUC", True, "count"),
    "BondStereoCount": ("BCC", True, "count"),
    "DefinedBondStereoCount": ("BCDC", True, "count"),
    "UndefinedBondStereoCount": ("BCUC", True, "count"),
}

EXPORT_PROPERTIES = [
    "MolecularFormula", "MolecularFormulaNoCharge", "MolecularWeight", "SMILES",
    "ConnectivitySMILES", "InChI", "InChIKey", "IUPACName", "Title", "XLogP",
    "ExactMass", "MonoisotopicMass", "TPSA", "Complexity", "Charge",
    "HBondDonorCount", "HBondAcceptorCount", "RotatableBondCount", "HeavyAtomCount",
    "IsotopeAtomCount", "AtomStereoCount", "DefinedAtomStereoCount",
    "UndefinedAtomStereoCount", "BondStereoCount", "DefinedBondStereoCount",
    "UndefinedBondStereoCount", "CovalentUnitCount", "PatentCount", "PatentFamilyCount",
    "AnnotationTypes", "AnnotationTypeCount", "SourceCategories", "LiteratureCount",
    "Volume3D", "XStericQuadrupole3D", "YStericQuadrupole3D", "ZStericQuadrupole3D",
    "FeatureCount3D", "FeatureAcceptorCount3D", "FeatureDonorCount3D",
    "FeatureAnionCount3D", "FeatureCationCount3D", "FeatureRingCount3D",
    "FeatureHydrophobeCount3D", "ConformerModelRMSD3D", "EffectiveRotorCount3D",
    "ConformerCount3D", "Fingerprint2D",
]

DEFAULT_PROPERTIES = ["MolecularFormula", "MolecularWeight", "XLogP", "TPSA", "HBondDonorCount", "HBondAcceptorCount", "RotatableBondCount", "InChIKey"]


def field_catalog():
    return {
        "structure_inputs": {
            "substructure": ["smiles", "smarts"],
            "superstructure": ["smiles"],
            "similarity": ["smiles"],
        },
        "filter_fields": {name: {"entrez_alias": alias, "integer": integer, "units": units} for name, (alias, integer, units) in FILTER_FIELDS.items()},
        "export_properties": EXPORT_PROPERTIES,
        "always_exported": ["CID", "SMILES", "PubChemURL"],
    }
