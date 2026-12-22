"""GeoNames feature-class letters expressed as AAT branches (place#286, place#402).

``fclasses`` is deprecated in favour of ``aat_types``. Only GeoNames records
carry the letter, so on its own the filter silently restricted results to one
source. Each letter now also matches the AAT concepts below *and their
descendants*, in every source. The lists are explicit because the letters do
not correspond to single AAT branches.
"""

FCLASS_AAT: dict[str, tuple[int, ...]] = {
    # administrative and political
    "a": (300261086, 300387047, 300387053, 300387048, 300000773, 300135982),
    # hydrography
    "h": (300266059, 300006191, 300006207, 300006075),
    # areas, parks, reserves
    "l": (300387575, 300008187, 300343519, 300386990, 300403956),
    # populated places
    "p": (300008347, 300000745, 300387200),
    # roads and railways
    "r": (300008217, 300003871, 300000626, 300007899, 300008591),
    # spot features: built works and complexes
    "s": (300004790, 300000202),
    # terrestrial landforms
    "t": (300266060,),
    # undersea landforms
    "u": (300387581,),
    # vegetation
    "v": (300008863, 300008631, 300404741, 300008876, 300386891, 300008874,
          300266061),
}


def aat_ids_for(fclasses) -> list[int]:
    """The AAT roots for the requested letters; unknown letters add nothing."""
    return sorted({i for f in fclasses for i in FCLASS_AAT.get(f.lower(), ())})
