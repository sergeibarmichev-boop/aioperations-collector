import pytest

from collector import ats, nearby

ROLE = {
    "forward_deployed": ["Forward Deployed Engineer", "Sr. Forward Deployed Engineer (FDE) - Financial Services",
                         "Forward-Deployed AI Engineer", "FDE", "Palantir FDSE", "Forward Deployed Strategist",
                         "Software Engineer (Forward Deployed)", "Staff Forward Deployment Engineer",
                         "Forward Deployed Machine Learning Engineer", "Forward Deployed Engineer, Intern - Campus Recruiting 2027"],
    "ai_implementation": ["AI Implementation Specialist", "AI Deployment Manager, Scale", "Deployment Strategist",
                          "AI deployment engineer (West)", "AI Growth Deployment Specialist"],
    "ai_enablement": ["AI Enablement Lead", "Director, AI Transformation", "AI Adoption Lead",
                      "VP, AI Strategy & Transformation", "Senior Project Manager, Automation & AI Transformation"],
    "ai_automation": ["AI Automation Engineer", "Director, Finance AI & Automation", "Intelligent Automation Developer",
                      "Senior Operations Analyst (Automation & AI)", "Software Engineer, Agentic Automation"],
    "applied_ai": ["Applied AI Engineer", "Member of Technical Staff - Applied AI", "Applied AI Architect, Cyber"],
}


@pytest.mark.parametrize("group,title", [(g, t) for g, ts in ROLE.items() for t in ts])
def test_groups(group, title):
    assert nearby.match(title) == (group, "role")


@pytest.mark.parametrize("title", ["Forward Deployed Product Manager", "Lead Product Manager, Forward Deployed",
                                   "Technical Recruiter, Forward Deployed Engineering", "Principal Product Manager, AI Agents & Automation",
                                   "Solutions Strategy & Operations Manager, Forward Deployed Engineering",
                                   "Senior Cloud Security Automation & AI Engineer", "Lead AI automation QA"])
def test_other_jobs_that_name_a_group_are_not_counted(title):
    assert nearby.match(title)[1] == "adjacent"


@pytest.mark.parametrize("title", ["MLOps Engineer, AI Deployment", "AIOps Automation Engineer", "Machine Learning Engineer, Applied AI",
                                   "Applied AI Research Engineer", "Software Engineer", "Network Deployment Engineer",
                                   "Sales Enablement Manager", "Test Automation Engineer", "Email Marketing Automation Manager",
                                   "Data Center Technician, AI Deployment", "AI Engineer", None, ""])
def test_out(title):
    assert nearby.match(title) is None


def test_workday_nearby_search_never_reaches_the_main_dataset(monkeypatch):
    def fake_get(url, session, body=None, etag=None):
        if body is None:
            return {"jobPostingInfo": {"jobDescription": "x", "location": "Austin, TX"}}
        if body["searchText"] == ats.WORKDAY_NEARBY_SEARCH:
            return {"total": 2, "jobPostings": [{"externalPath": "/a", "title": "AI Operations Manager"},
                                                {"externalPath": "/b", "title": "Forward Deployed Engineer, Agentic"}]}
        return {"total": 1, "jobPostings": [{"externalPath": "/a", "title": "AI Operations Manager"}] if body["offset"] == 0 else []}
    monkeypatch.setattr(ats, "_get", fake_get)
    got = {p.ats_job_id: p for p in ats.fetch_workday("t|wd1|s", None)}
    assert got["/a"].nearby_only is False and got["/b"].nearby_only is True
    assert got["/b"].description == "x"      # nearby titles get their full text too


def test_workday_nearby_search_failure_keeps_the_board(monkeypatch):
    def fake_get(url, session, body=None, etag=None):
        if body and body["searchText"] == ats.WORKDAY_NEARBY_SEARCH:
            raise ats.FeedError("HTTP 429")
        return {"total": 1, "jobPostings": [{"externalPath": "/a", "title": "Clerk"}] if body and body["offset"] == 0 else []}
    monkeypatch.setattr(ats, "_get", fake_get)
    assert [p.ats_job_id for p in ats.fetch_workday("t|wd1|s", None)] == ["/a"]
