"""GitHub parser using the official REST API (repos, issues, PRs, releases)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ..core.html_sanitize import sanitize_rich_html
from ..core.models import ExtractedSource, ParsedContent, SpecItem, StatItem
from .base import BaseParser, ParseContext, format_count

REPO_PATTERN = re.compile(r"^/([^/]+)/([^/]+?)(?:\.git)?/?$")
ISSUE_PR_PATTERN = re.compile(r"^/([^/]+)/([^/]+)/(issues|pull)/(\d+)/?$")
RELEASE_PATTERN = re.compile(r"^/([^/]+)/([^/]+)/releases/tag/([^/]+)/?$")


class GitHubParser(BaseParser):
    """Parser for GitHub repositories, issues, pull requests, and releases."""

    platform_id = "github"
    display_name = "GitHub"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in {"github.com", "www.github.com"}

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        path = urlparse(url).path
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "astrbot_plugin_info_parser",
        }
        if ctx.config.github_token:
            headers["Authorization"] = f"Bearer {ctx.config.github_token}"

        if m := ISSUE_PR_PATTERN.match(path):
            owner, repo, kind, number = m.groups()
            api_kind = "pulls" if kind == "pull" else "issues"
            resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/{api_kind}/{number}",
                use_proxy=True,
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
            user = data.get("user") or {}
            labels = [
                str(lb.get("name"))
                for lb in (data.get("labels") or [])
                if lb.get("name")
            ]
            state = "已合并" if data.get("merged") else str(data.get("state") or "")
            specs = [
                SpecItem("仓库", f"{owner}/{repo}"),
                SpecItem("状态", state),
            ]
            if kind == "pull":
                specs.append(
                    SpecItem(
                        "变更",
                        f"+{data.get('additions', 0)} / -{data.get('deletions', 0)}",
                    )
                )
            return ParsedContent(
                platform="github",
                platform_name=self.display_name,
                content_type="Pull Request" if kind == "pull" else "Issue",
                url=str(data.get("html_url") or url),
                title=f"#{number} {data.get('title') or ''}",
                body=str(data.get("body") or "").strip(),
                author_name=str(user.get("login") or ""),
                author_avatar=str(user.get("avatar_url") or ""),
                publish_time=str(data.get("created_at") or "")[:10],
                stats=[
                    StatItem("评论", format_count(data.get("comments", 0))),
                    StatItem("状态", state),
                ],
                specs=specs,
                tags=labels[:6],
            )

        if m := RELEASE_PATTERN.match(path):
            owner, repo, tag = m.groups()
            resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}",
                use_proxy=True,
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
            author = data.get("author") or {}
            assets = data.get("assets") or []
            total_dl = sum(int(a.get("download_count") or 0) for a in assets)
            return ParsedContent(
                platform="github",
                platform_name=self.display_name,
                content_type="Release",
                url=str(data.get("html_url") or url),
                title=f"{owner}/{repo} {data.get('name') or tag}",
                body=str(data.get("body") or "").strip(),
                author_name=str(author.get("login") or owner),
                author_avatar=str(author.get("avatar_url") or ""),
                publish_time=str(data.get("published_at") or "")[:10],
                stats=[
                    StatItem("附件", str(len(assets))),
                    StatItem("总下载", format_count(total_dl)),
                ],
                specs=[
                    SpecItem("Tag", str(data.get("tag_name") or tag)),
                    SpecItem("预发布", "是" if data.get("prerelease") else "否"),
                ],
            )

        if m := REPO_PATTERN.match(path):
            owner, repo = m.groups()
            if owner in {"topics", "settings", "notifications", "explore", "orgs"}:
                raise ValueError(f"Unsupported GitHub path: {path}")
            resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}",
                use_proxy=True,
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
            owner_info = data.get("owner") or {}
            license_info = data.get("license") or {}
            specs: list[SpecItem] = []
            if data.get("language"):
                specs.append(SpecItem("语言", str(data["language"])))
            if license_info.get("spdx_id"):
                specs.append(SpecItem("协议", str(license_info["spdx_id"])))
            if data.get("default_branch"):
                specs.append(SpecItem("默认分支", str(data["default_branch"])))
            if data.get("archived"):
                specs.append(SpecItem("状态", "已归档"))
            extra_cards: list[dict[str, str]] = []
            try:
                readme_headers = dict(headers)
                readme_headers["Accept"] = "application/vnd.github.html+json"
                readme_resp = await ctx.http.get(
                    f"https://api.github.com/repos/{owner}/{repo}/readme",
                    use_proxy=True,
                    headers=readme_headers,
                )
                if readme_resp.status_code == 200 and readme_resp.text.strip():
                    readme_html = sanitize_rich_html(readme_resp.text)
                    if readme_html:
                        extra_cards.append(
                            {
                                "template": "github_readme",
                                "title": f"{data.get('full_name') or f'{owner}/{repo}'} · README",
                                "subtitle": "README.md",
                                "html_content": readme_html,
                            }
                        )
            except Exception:
                pass

            return ParsedContent(
                platform="github",
                platform_name=self.display_name,
                content_type="Repository",
                url=str(data.get("html_url") or url),
                title=str(data.get("full_name") or f"{owner}/{repo}"),
                body=str(data.get("description") or "").strip(),
                author_name=str(owner_info.get("login") or owner),
                author_avatar=str(owner_info.get("avatar_url") or ""),
                publish_time=f"更新于 {str(data.get('pushed_at') or '')[:10]}",
                cover_url="",
                stats=[
                    StatItem("Stars", format_count(data.get("stargazers_count", 0))),
                    StatItem("Forks", format_count(data.get("forks_count", 0))),
                    StatItem("Issues", format_count(data.get("open_issues_count", 0))),
                    StatItem(
                        "Watchers", format_count(data.get("subscribers_count", 0))
                    ),
                ],
                specs=specs,
                tags=[str(t) for t in (data.get("topics") or [])[:8]],
                extra_cards=extra_cards,
            )

        raise ValueError(f"Unsupported GitHub URL: {url}")
