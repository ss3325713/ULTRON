"""ULTRON Open-Source Study Resource Fetcher & Formula Library.

Integrates curated open-source GitHub study projects and live internet APIs:
1. GitHub REST API (open-source study guides, roadmaps, code examples, cheat sheets)
2. Wikimedia REST API (instant Wikipedia concept summaries & links)
3. arXiv Atom API (scientific papers & abstracts for Physics, Math, CS, AI)
4. Curated Open-Source Learning Repositories (OSSU, Developer Roadmap, Free Books, TheAlgorithms)
5. Structured LaTeX Math & Physics Formula Cheat Sheets
"""

import urllib.parse
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional
import requests

USER_AGENT = "ULTRON-StudyCompanion/2.0 (Educational Assistant)"

CURATED_GITHUB_RESOURCES: Dict[str, List[Dict[str, str]]] = {
    "computer science": [
        {"name": "ossu/computer-science", "url": "https://github.com/ossu/computer-science", "desc": "Path to a free self-taught education in Computer Science (MIT/Stanford curricula)."},
        {"name": "jwasham/coding-interview-university", "url": "https://github.com/jwasham/coding-interview-university", "desc": "Complete CS study plan covering algorithms, data structures, and systems."},
    ],
    "algorithms": [
        {"name": "TheAlgorithms/Python", "url": "https://github.com/TheAlgorithms/Python", "desc": "All core algorithms implemented cleanly in Python for learning."},
        {"name": "trekhleb/javascript-algorithms", "url": "https://github.com/trekhleb/javascript-algorithms", "desc": "Algorithms and data structures with explanations and visualizations."},
        {"name": "seanprashad/leetcode-patterns", "url": "https://github.com/seanprashad/leetcode-patterns", "desc": "Curated pattern-based coding & DSA practice guide."},
    ],
    "programming": [
        {"name": "EbookFoundation/free-programming-books", "url": "https://github.com/EbookFoundation/free-programming-books", "desc": "Massive open library of freely available programming & CS textbooks."},
        {"name": "kamranahmedse/developer-roadmap", "url": "https://github.com/kamranahmedse/developer-roadmap", "desc": "Interactive study roadmaps, guides, and skill trees for developers."},
    ],
    "ai & machine learning": [
        {"name": "microsoft/ML-For-Beginners", "url": "https://github.com/microsoft/ML-For-Beginners", "desc": "12-week, 26-lesson open Machine Learning curriculum with quizzes and labs."},
        {"name": "karpathy/nn-zero-to-hero", "url": "https://github.com/karpathy/nn-zero-to-hero", "desc": "Neural networks built from scratch step-by-step by Andrej Karpathy."},
        {"name": "d2l-ai/d2l-en", "url": "https://github.com/d2l-ai/d2l-en", "desc": "Dive into Deep Learning: interactive open-source book with math & code."},
    ],
    "mathematics & physics": [
        {"name": "3b1b/manim", "url": "https://github.com/3b1b/manim", "desc": "3Blue1Brown visual math engine for intuitive calculus & linear algebra."},
        {"name": "taladan/Mathematics", "url": "https://github.com/ossu/math", "desc": "OSSU open-source self-taught Mathematics curriculum."},
    ],
}

MATH_PHYSICS_CHEATSHEETS: Dict[str, Dict[str, Any]] = {
    "calculus": {
        "title": "Calculus: Derivatives & Integrals",
        "formulas": [
            {"name": "Power Rule", "latex": r"\frac{d}{dx}(x^n) = n x^{n-1}, \quad \int x^n\,dx = \frac{x^{n+1}}{n+1} + C \;(n \neq -1)"},
            {"name": "Chain Rule", "latex": r"\frac{d}{dx}[f(g(x))] = f'(g(x))\cdot g'(x)"},
            {"name": "Product & Quotient", "latex": r"(uv)' = u'v + uv', \quad \left(\frac{u}{v}\right)' = \frac{u'v - uv'}{v^2}"},
            {"name": "Exponential & Log", "latex": r"\frac{d}{dx}(e^x) = e^x, \quad \frac{d}{dx}(\ln x) = \frac{1}{x}"},
            {"name": "Integration by Parts", "latex": r"\int u\,dv = uv - \int v\,du"},
        ],
    },
    "algebra": {
        "title": "Algebra & Quadratic Equations",
        "formulas": [
            {"name": "Quadratic Formula", "latex": r"x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a}"},
            {"name": "Binomial Theorem", "latex": r"(a+b)^n = \sum_{k=0}^{n} \binom{n}{k} a^{n-k} b^k"},
            {"name": "Logarithm Laws", "latex": r"\log_b(xy) = \log_b x + \log_b y, \quad \log_b\!\left(\frac{x}{y}\right) = \log_b x - \log_b y"},
            {"name": "Geometric Series", "latex": r"S_n = a\frac{1 - r^n}{1 - r}, \quad S_\infty = \frac{a}{1-r} \;(|r| < 1)"},
        ],
    },
    "trigonometry": {
        "title": "Trigonometric Identities",
        "formulas": [
            {"name": "Pythagorean", "latex": r"\sin^2\theta + \cos^2\theta = 1, \quad 1 + \tan^2\theta = \sec^2\theta"},
            {"name": "Sum & Difference", "latex": r"\sin(A \pm B) = \sin A\cos B \pm \cos A\sin B"},
            {"name": "Double Angle", "latex": r"\sin 2\theta = 2\sin\theta\cos\theta, \quad \cos 2\theta = \cos^2\theta - \sin^2\theta"},
        ],
    },
    "physics": {
        "title": "Physics: Mechanics, Waves & Thermodynamics",
        "formulas": [
            {"name": "Kinematics", "latex": r"v = u + at, \quad s = ut + \frac{1}{2}at^2, \quad v^2 = u^2 + 2as"},
            {"name": "Newton's Second Law & Momentum", "latex": r"\vec{F} = \frac{d\vec{p}}{dt} = m\vec{a}, \quad K = \frac{1}{2}mv^2 = \frac{p^2}{2m}"},
            {"name": "Gravitation", "latex": r"F = \frac{G m_1 m_2}{r^2}, \quad g = \frac{GM}{R^2}"},
            {"name": "First Law of Thermodynamics", "latex": r"\Delta U = Q - W, \quad PV = nRT"},
            {"name": "Wave & Photon Energy", "latex": r"v = f\lambda, \quad E = hf = \frac{hc}{\lambda}"},
        ],
    },
    "linear_algebra": {
        "title": "Linear Algebra: Vectors & Matrices",
        "formulas": [
            {"name": "2x2 Determinant & Inverse", "latex": r"\det\begin{pmatrix}a & b\\ c & d\end{pmatrix} = ad - bc, \quad A^{-1} = \frac{1}{ad-bc}\begin{pmatrix}d & -b\\ -c & a\end{pmatrix}"},
            {"name": "Dot Product", "latex": r"\mathbf{a}\cdot\mathbf{b} = \sum_i a_i b_i = \|\mathbf{a}\|\|\mathbf{b}\|\cos\theta"},
            {"name": "Eigenvalue Equation", "latex": r"A\mathbf{v} = \lambda\mathbf{v}, \quad \det(A - \lambda I) = 0"},
        ],
    },
    "probability": {
        "title": "Probability & Statistics",
        "formulas": [
            {"name": "Bayes' Theorem", "latex": r"P(A \mid B) = \frac{P(B \mid A) P(A)}{P(B)}"},
            {"name": "Variance & Std Dev", "latex": r"\sigma^2 = \mathrm{Var}(X) = E[X^2] - (E[X])^2"},
            {"name": "Normal Distribution PDF", "latex": r"f(x) = \frac{1}{\sigma\sqrt{2\pi}} e^{-\frac{1}{2}\left(\frac{x-\mu}{\sigma}\right)^2}"},
        ],
    },
}


class StudyResourceFetcher:
    """Fetches open educational resources from GitHub, Wikipedia, arXiv, and built-in cheatsheets."""

    def fetch_wikipedia_summary(self, topic: str) -> Dict[str, Any]:
        """Pulls clean summary & URL from Wikimedia REST API."""
        clean = topic.strip()
        if not clean:
            return {"success": False, "error": "Empty topic"}

        # First search Wikimedia OpenSearch or direct summary
        formatted = urllib.parse.quote(clean.replace(" ", "_"))
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{formatted}"
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "success": True,
                    "title": data.get("title", clean),
                    "description": data.get("description", ""),
                    "extract": data.get("extract", ""),
                    "url": data.get("content_urls", {}).get("desktop", {}).get("page", ""),
                }
            # Fallback: Wikipedia opensearch to resolve exact article title
            search_url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={urllib.parse.quote(clean)}&limit=1&format=json"
            s_resp = requests.get(search_url, headers={"User-Agent": USER_AGENT}, timeout=5)
            if s_resp.status_code == 200:
                s_data = s_resp.json()
                if len(s_data) >= 2 and s_data[1]:
                    resolved = urllib.parse.quote(s_data[1][0].replace(" ", "_"))
                    r2 = requests.get(
                        f"https://en.wikipedia.org/api/rest_v1/page/summary/{resolved}",
                        headers={"User-Agent": USER_AGENT},
                        timeout=5,
                    )
                    if r2.status_code == 200:
                        d2 = r2.json()
                        return {
                            "success": True,
                            "title": d2.get("title", clean),
                            "description": d2.get("description", ""),
                            "extract": d2.get("extract", ""),
                            "url": d2.get("content_urls", {}).get("desktop", {}).get("page", ""),
                        }
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {"success": False, "error": f"No Wikipedia summary found for '{clean}'."}

    def search_github_study_repos(self, topic: str, limit: int = 4) -> Dict[str, Any]:
        """Searches GitHub for top open-source study guides, notes, or code repositories on a topic."""
        clean = topic.strip()
        q = f"{clean} study guide OR tutorial OR notes OR awesome in:name,description,topics"
        url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(q)}&sort=stars&order=desc&per_page={limit}"
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
                timeout=6,
            )
            if resp.status_code == 200:
                items = resp.json().get("items", [])
                repos = []
                for it in items:
                    repos.append({
                        "name": it.get("full_name", ""),
                        "description": (it.get("description") or "Open-source study repository")[:140],
                        "stars": it.get("stargazers_count", 0),
                        "language": it.get("language") or "Docs",
                        "url": it.get("html_url", ""),
                    })
                return {"success": True, "topic": clean, "repos": repos}
        except Exception as e:
            print(f"[StudyResources] GitHub search fallback ({e})")

        # Offline / rate-limit fallback: match curated repos
        low = clean.lower()
        matched = []
        for cat, items in CURATED_GITHUB_RESOURCES.items():
            if any(w in low for w in cat.split()) or cat in low:
                for it in items:
                    matched.append({
                        "name": it["name"],
                        "description": it["desc"],
                        "stars": 10000,
                        "language": "Curated",
                        "url": it["url"],
                    })
        if not matched:
            for it in CURATED_GITHUB_RESOURCES["computer science"] + CURATED_GITHUB_RESOURCES["programming"]:
                matched.append({
                    "name": it["name"],
                    "description": it["desc"],
                    "stars": 10000,
                    "language": "Curated",
                    "url": it["url"],
                })
        return {"success": True, "topic": clean, "repos": matched[:limit], "curated_fallback": True}

    def search_arxiv_papers(self, topic: str, limit: int = 3) -> Dict[str, Any]:
        """Searches arXiv Atom API for open-access academic papers."""
        clean = topic.strip()
        url = f"https://export.arxiv.org/api/query?search_query=all:{urllib.parse.quote(clean)}&start=0&max_results={limit}"
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=6)
            if resp.status_code == 200:
                root = ET.fromstring(resp.text)
                ns = {"atom": "http://www.w3.org/2005/Atom"}
                papers = []
                for entry in root.findall("atom:entry", ns):
                    title_el = entry.find("atom:title", ns)
                    summary_el = entry.find("atom:summary", ns)
                    id_el = entry.find("atom:id", ns)
                    if title_el is not None:
                        papers.append({
                            "title": " ".join((title_el.text or "").split()),
                            "summary": " ".join((summary_el.text or "").split())[:220] + "...",
                            "url": (id_el.text or "").strip() if id_el is not None else "",
                        })
                return {"success": True, "topic": clean, "papers": papers}
        except Exception as e:
            return {"success": False, "error": str(e), "papers": []}
        return {"success": False, "papers": []}

    def get_cheatsheet(self, topic: str) -> Optional[Dict[str, Any]]:
        """Matches a built-in LaTeX math or physics formula sheet."""
        low = topic.lower().strip()
        mapping = {
            "calculus": ["calculus", "derivative", "integral", "differentiation", "integration"],
            "algebra": ["algebra", "quadratic", "binomial", "logarithm", "series"],
            "trigonometry": ["trig", "trigonometry", "sin", "cos", "tan"],
            "physics": ["physics", "kinematics", "newton", "thermodynamics", "gravitation", "mechanics", "wave", "optics"],
            "linear_algebra": ["linear algebra", "matrix", "matrices", "vector", "eigen"],
            "probability": ["probability", "statistics", "bayes", "variance", "distribution"],
        }
        for key, kws in mapping.items():
            if any(k in low for k in kws):
                return MATH_PHYSICS_CHEATSHEETS[key]
        return None

    def gather_study_pack(self, topic: str, include_arxiv: bool = False) -> Dict[str, Any]:
        """Gathers a unified study pack: Wikipedia summary, GitHub open repos, and cheat sheets."""
        wiki = self.fetch_wikipedia_summary(topic)
        github = self.search_github_study_repos(topic, limit=4)
        cheatsheet = self.get_cheatsheet(topic)
        arxiv = self.search_arxiv_papers(topic, limit=2) if include_arxiv else {"papers": []}

        return {
            "success": True,
            "topic": topic,
            "wikipedia": wiki if wiki.get("success") else None,
            "github_repos": github.get("repos", []),
            "cheatsheet": cheatsheet,
            "arxiv_papers": arxiv.get("papers", []),
        }
