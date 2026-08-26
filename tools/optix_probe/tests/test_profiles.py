from optix_probe.profiles import PROFILES


def test_profiles_match_issue_914_matrix():
    assert [(profile.width, profile.height, profile.samples, profile.uses_nis) for profile in PROFILES] == [
        (3072, 2048, 16, False),
        (1536, 1024, 16, True),
        (2048, 1365, 8, True),
        (2048, 1365, 16, True),
    ]
