"""Conservative item groups for high-level build directions, not hero rules."""
from __future__ import annotations

EARLY_FUNCTIONAL = frozenset("""
boots magic_stick magic_wand bracer wraith_band null_talisman soul_ring
bottle orb_of_corrosion ring_of_basilius headdress buckler falcon_blade
urn_of_shadows pavise power_treads phase_boots arcane_boots tranquil_boots
travel_boots travel_boots_2 hand_of_midas infused_raindrop
""".split())
CORE_FUNCTIONAL = frozenset("""
blink overwhelming_blink swift_blink arcane_blink aghanims_shard
gem ultimate_scepter ultimate_scepter_2 moon_shard
black_king_bar battle_fury manta butterfly heart skadi abyssal_blade
maelstrom mjollnir gleipnir radiant radiance basher orchid bloodthorn
desolator diffusal_blade disperser sphere linken_sphere satanic
silver_edge invis_sword monkey_king_bar greater_crit midas
octarine_core refresher sheepstick shivas_guard eternal_shroud
pipe crimson_guard lotus_orb blade_mail vanguard solar_crest
heavens_halberd hurricane_pike dragon_lance force_staff glimmer_cape
aeon_disk spirit_vessel cyclones cyclone wind_waker eul
rod_of_atos kaya sange yasha kaya_and_sange sange_and_yasha yasha_and_kaya
armlet echo_sabre harpoon phylactery khanda revenants_brooch
veil_of_discord assault bloodstone dagon dagon_2 dagon_3 dagon_4 dagon_5
mekansm guardian_greaves holy_locket drums boots_of_bearing
""".split())
RAW_PARTS = frozenset("""
branches gauntlets slippers mantle circlet belt_of_strength boots_of_elves
robe ogre_axe blade_of_alacrity staff_of_wizardry ultimate_orb
blades_of_attack broadsword claymore mithril_hammer demon_edge
reaver eaglesong mystic_staff sacred_relic hyperstone platemail
chainmail helm_of_iron_will ring_of_health void_stone vitality_booster
energy_booster point_booster soul_booster talisman_of_evasion
quarterstaff javelin blitz_knuckles gloves lifesteal voodoo_mask
fluffy_hat crown wind_lace ring_of_protection ring_of_regen
""".split())
CONSUMABLE = frozenset("""
tango tango_single flask clarity enchanted_mango faerie_fire
ward_observer ward_sentry ward_dispenser tpscroll smoke_of_deceit dust
blood_grenade tome_of_knowledge cheese refresher_shard
""".split())


def purchase_phase(seconds):
    if seconds <= 0:
        return "start"
    if seconds < 600:
        return "early"
    if seconds < 1500:
        return "mid"
    return "late"


def recommendable(key, metadata, phase, *, raw=False):
    if raw:
        return True
    if not key or key.startswith("recipe"):
        return False
    metadata=metadata or {}
    if phase=="start":
        # The explicit opening query includes cheap components and consumables.
        return True
    if key in CORE_FUNCTIONAL or key in EARLY_FUNCTIONAL and phase=="early":
        return True
    if key in RAW_PARTS or key in CONSUMABLE or metadata.get("qual") in ("consumable","component"):
        return False
    if metadata.get("components"):
        return True
    return False
