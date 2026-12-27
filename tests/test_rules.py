from collector import rules


def test_prefilter_hits():
    for t in ["AI Operations Specialist", "Head of AI Operations", "AI Ops Analyst", "Agent Operator",
              "AI Agent Operations Lead", "Agentic Workflow Specialist", "AI Automation Specialist",
              "Operations Manager, AI Agents"]:
        assert rules.prefilter(t), t


def test_prefilter_misses():
    for t in ["MLOps Engineer", "Software Engineer", "Account Executive", "Machine Learning Engineer",
              "Data Center Operations Technician", "Sales Operations Manager",
              # found out of scope in the Dec 19, 2026 review
              "Staff Security Engineer, Agentic", "Group Product Manager, DevAI & Agentic Workflows",
              "Learning Experience Designer, Agentic Content", "Insurance Operations Specialist (Former Agent)",
              "Operations Manager, Call Center Agents", "Software Engineer - Python, Agentic Systems, Quantitative Trading"]:
        assert rules.prefilter(t) is None, t


def test_prefilter_tracks():
    # operator side
    for t in ["Agentic Operator, Growth Marketing", "Agentic Transformation Manager", "Agentic Workflow Builder, Claims"]:
        assert rules.prefilter(t) in ("agentic_ops", "ops_of_ai", "ai_then_ops"), t
    # engineering side still enters the dataset (own track)
    for t in ["Agentic AI Engineer", "Forward Deployed Engineer, Agentic Platform", "Staff Software Engineer, Agentic Applications"]:
        assert rules.prefilter(t) == "agentic_eng", t


def test_location():
    l = rules.parse_location("San Francisco, CA")
    assert l["state"] == "CA" and l["us_eligible"] and l["pay_transparency_state"]
    assert rules.parse_location("Remote - US")["us_eligible"] is True
    assert rules.parse_location("Remote - US")["remote"] == "remote"
    assert rules.parse_location("London, UK")["us_eligible"] is False
    assert rules.parse_location("New York, New York")["state"] == "NY"


def test_pay_law_states():
    for place in ("Richmond, VA", "Portland, ME", "Hartford, CT"):        # laws in force since July and October 2026
        assert rules.parse_location(place)["pay_transparency_state"] is True, place
    for place in ("Austin, TX", "Wilmington, DE", "Las Vegas, NV"):
        assert rules.parse_location(place)["pay_transparency_state"] is False, place


def test_salary():
    s = rules.parse_salary("The base pay range is $120,000 - $160,000 USD per year.")
    assert s["salary_min"] == 120000 and s["salary_max"] == 160000 and s["salary_period"] == "year"
    h = rules.parse_salary("Pay: $25 - $32 per hour")
    assert h["salary_period"] == "hour"
    k = rules.parse_salary("$90K–$120K")
    assert k["salary_max"] == 120000
    assert rules.parse_salary("We raised $5 - $10 million") is None


def test_tools():
    t = rules.find_tools("Experience with n8n, Zapier and OpenAI APIs; Python and SQL; Salesforce Agentforce")
    assert {"n8n", "Zapier", "OpenAI", "Python", "SQL", "Salesforce Agentforce"} <= set(t)


def test_foreign_region_codes_are_not_us_states():
    from collector import rules
    for args in [("Utrecht", None, "UT"), ("Utrecht", "NL", "UT"), ("Madrid", "Spain", "MD"), ("Madrid, MD, Spain",)]:
        d = rules.parse_location(*args)
        assert d["us_eligible"] is False and d["state"] is None, args
    for loc in ["Salt Lake City, UT", "London, KY", "Paris, TX", "Remote - US"]:
        assert rules.parse_location(loc)["us_eligible"] is True, loc


def test_washington_dc_is_not_washington_state():
    from collector.rules import parse_location
    for loc in ("Washington, D.C.", "Washington DC", "Remote - Washington D.C.; Washington, D.C.", "Washington, DC"):
        assert parse_location(loc)["state"] == "DC", loc
    for loc in ("Seattle, Washington", "Bellevue, WA", "Vancouver, Washington, United States"):
        assert parse_location(loc)["state"] == "WA", loc


def test_us_label_on_a_job_abroad():
    from collector.rules import abroad
    assert abroad("Canada, US, United States", "") == "CA"          # Miratech, Dec 26
    assert abroad("All Cities, CANADA, United States", "") == "CA"
    assert abroad("Toronto", "") == "CA"                            # Pencil: the feed's country field said US
    note = "NOTE: Although this position is in support of our US Government work, this role is located in "
    assert abroad("Washington, D.C.", note + "Seoul, South Korea.") == "KR"
    assert abroad("Washington, D.C.", note + "Wiesbaden, Germany.") == "DE"
    for loc in ("United States or Ontario, Canada", "Remote (United States | Canada)", "Dublin, , United States", "Remote, Global",
                "Santa Clara, California, United States; Toronto, Ontario, Canada", "Remote - USA, CAN, MEX", None):
        assert abroad(loc, "") is None, loc
    for text in ("This role is based in our NYC, SF, or London office", "This role is located in Canada or the United States",
                 "Open to candidates located in the United States or Brazil", "We are based in India"):
        assert abroad("New York, NY", text) is None, text


def test_one_tool_one_name():
    assert rules.tool_names(["MCP", "Model Context Protocol", "Amazon Bedrock", "AWS Bedrock", "custom GPTs", "Custom GPTs", " "]) == \
        ["AWS Bedrock", "Custom GPTs", "MCP"]
    assert rules.tool_names(None) == []
    # other products and editions keep their own names
    for t in ["ChatGPT Enterprise", "Azure OpenAI", "Claude Code", "SharePoint Online", "React"]:
        assert rules.tool_names([t]) == [t]
    # the names we count are final, and the ones found by our own rules are among them
    assert all(rules.tool_names([v]) == [v] for v in [*rules.TOOL_NAMES.values(), *rules.TOOLS])
