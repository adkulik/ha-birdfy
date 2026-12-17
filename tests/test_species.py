"""Species name translation, including the sex Birdfy adds in brackets (#37)."""

from custom_components.birdfy_connect.species import load_language, translate


def test_sexed_species_are_translated():
    for lang in ("fr", "hu", "ja"):
        load_language(lang)
    base = translate("House Sparrow", "fr")
    assert base and base != "House Sparrow"
    assert translate("House Sparrow (male)", "fr") == f"{base} (mâle)"
    assert translate("House sparrow (Female)", "fr") == f"{base} (femelle)"
    assert translate("Eurasian Blackcap (male)", "fr").endswith("(mâle)")
    assert translate("Great Tit (female)", "hu").endswith("(tojó)")
    ja = translate("House Sparrow (male)", "ja")
    assert ja.endswith(" ♂") and "Sparrow" not in ja
    # English and unknown species stay as they are
    assert translate("House Sparrow (male)", "en") == "House Sparrow (male)"
    assert translate("Unknownbird (male)", "fr") == "Unknownbird (male)"
