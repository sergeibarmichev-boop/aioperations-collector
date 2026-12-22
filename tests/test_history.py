from collector.counting import annual_mid


def test_annual_mid():
    assert annual_mid({"salary_min": 120000, "salary_max": 160000, "salary_period": "year"}) == 140000
    assert annual_mid({"salary_min": 150000, "salary_max": None}) == 150000
    assert annual_mid({"salary_min": 40, "salary_max": 60, "salary_period": "hour"}) is None
    assert annual_mid({"salary_min": None, "salary_max": None}) is None
    assert annual_mid({"salary_min": 100, "salary_max": 200, "salary_period": "year"}) is None   # junk
