"""GitHub Fork discovery and upstream synchronization."""

from concurrent.futures import ThreadPoolExecutor

import requests


class ForkSynchronizer:
    """Synchronize GitHub forks with their upstream repositories."""

    def __init__(self, github_client):
        self.github = github_client
        # Set when GitHub rejects the sign-in (HTTP 401) while checking a fork.
        self.rejected_sign_in = None
        # How many forks are read from GitHub at the same time. Only read-only
        # checks may raise it; forks are always synchronized one by one.
        self.check_workers = 1
        self.last_diagnostics = {
            "owned_repositories": 0,
            "fork_candidates": 0,
            "valid_forks": 0,
            "unavailable_forks": 0,
        }

    @staticmethod
    def _is_account_wide_error(error):
        """Tell token and rate-limit failures from ones limited to a single fork."""
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)
        if status_code in (401, 429):
            return True
        if status_code != 403:
            return False
        headers = getattr(response, "headers", None)
        if hasattr(headers, "get") and str(headers.get("X-RateLimit-Remaining")) == "0":
            return True
        return "rate limit" in ForkSynchronizer._github_error_details(error).lower()

    def _load_fork(self, repository):
        """Return ``(fork, unavailable)``; the fork is None when it must be left out."""
        parent = repository.get("parent")
        upstream_full_name = parent.get("full_name") if isinstance(parent, dict) else None
        upstream_branch = parent.get("default_branch") if isinstance(parent, dict) else None

        # The /user/repos listing may omit parent metadata. Fetch the
        # individual repository resource before deciding it is not a fork.
        if (
            (not isinstance(upstream_full_name, str) or not upstream_full_name.strip())
            or (not isinstance(upstream_branch, str) or not upstream_branch.strip())
        ):
            full_name = repository.get("full_name")
            get_repository = getattr(self.github, "get_repository", None)
            if isinstance(full_name, str) and callable(get_repository):
                try:
                    details = get_repository(full_name)
                except requests.exceptions.HTTPError as error:
                    response = getattr(error, "response", None)
                    if getattr(response, "status_code", None) == 404:
                        return None, True
                    if self._is_account_wide_error(error):
                        raise
                    return {
                        **repository,
                        "discovery_error": (
                            "Could not load this fork from GitHub. "
                            f"{self._github_error_details(error)}"
                        ),
                    }, True
                if isinstance(details, dict):
                    repository = details
                    parent = repository.get("parent")
                    upstream_full_name = parent.get("full_name") if isinstance(parent, dict) else None
                    upstream_branch = parent.get("default_branch") if isinstance(parent, dict) else None

        if (
            not isinstance(upstream_full_name, str)
            or not upstream_full_name.strip()
            or not isinstance(upstream_branch, str)
            or not upstream_branch.strip()
        ):
            return None, False
        return repository, False

    def get_forks(self, names=None):
        """Find valid forks belonging to the authenticated account.

        Pass ``names`` to load details only for those repositories; each fork
        costs one extra GitHub request. A fork whose details GitHub refuses to
        return is kept with a ``discovery_error`` so it is reported on its own
        instead of failing the whole list.
        """
        repositories = self.github.list_repositories()
        if not isinstance(repositories, list):
            raise ValueError("Invalid repository list returned by GitHub.")
        wanted = None if names is None else set(names)

        owned_repositories = len(repositories)
        fork_candidates = sum(
            1 for repository in repositories
            if isinstance(repository, dict) and repository.get("fork") is True
        )
        loaded = self._read_each(self._load_fork, [
            repository for repository in repositories
            if isinstance(repository, dict)
            and repository.get("fork") is True
            and (wanted is None or repository.get("full_name") in wanted)
        ])
        forks = [fork for fork, _ in loaded if fork is not None]
        unavailable_forks = sum(1 for _, unavailable in loaded if unavailable)

        self.last_diagnostics = {
            "owned_repositories": owned_repositories,
            "fork_candidates": fork_candidates,
            "valid_forks": sum(1 for fork in forks if "discovery_error" not in fork),
            "unavailable_forks": unavailable_forks,
        }
        return forks

    def _read_each(self, read, items):
        """Call ``read`` for every item and return the results in the same order."""
        workers = min(self.check_workers, len(items))
        if workers <= 1:
            return [read(item) for item in items]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(read, item) for item in items]
            try:
                return [future.result() for future in futures]
            except BaseException:
                # A rejected sign-in or a rate limit concerns every fork.
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    def get_last_diagnostics(self):
        """Return read-only counters from the last fork discovery."""
        return dict(self.last_diagnostics)

    def compare_fork_diagnostic(self, repo, *, request_id: str | None = None, account_login: str | None = None):
        """Read-only compare diagnostic for one discovered fork (no state changes)."""
        import uuid

        req_id = request_id or str(uuid.uuid4())
        record = {
            "request_id": req_id,
            "account_login": account_login,
            "repository_full_name": repo.get("full_name") if isinstance(repo, dict) else None,
            "repository_id": repo.get("id") if isinstance(repo, dict) else None,
            "fork": repo.get("fork") if isinstance(repo, dict) else None,
            "owner_login": (repo.get("owner") or {}).get("login") if isinstance(repo, dict) and isinstance(repo.get("owner"), dict) else None,
            "parent_full_name": None,
            "parent_id": None,
            "source_full_name": None,
            "source_id": None,
            "fork_default_branch": repo.get("default_branch") if isinstance(repo, dict) else None,
            "upstream_default_branch": None,
            "upstream_full_name_arg": None,
            "fork_full_name_arg": None,
            "fork_branch_arg": None,
            "upstream_branch_arg": None,
            "compare_endpoint": None,
            "basehead": None,
            "base": None,
            "head": None,
            "http_status": None,
            "raw_status": None,
            "ahead_by": None,
            "behind_by": None,
            "total_commits": None,
            "request_start_time": None,
            "request_end_time": None,
            "duration_ms": None,
            "origin": "fresh_api",
            "result_state": "UNVERIFIED",
            "derived_status": None,
            "message": None,
        }

        if not isinstance(repo, dict):
            record["message"] = "Invalid repository data."
            record["origin"] = "error"
            return record

        parent = repo.get("parent")
        source = repo.get("source")
        record["parent_full_name"] = parent.get("full_name") if isinstance(parent, dict) else None
        record["parent_id"] = parent.get("id") if isinstance(parent, dict) else None
        record["source_full_name"] = source.get("full_name") if isinstance(source, dict) else None
        record["source_id"] = source.get("id") if isinstance(source, dict) else None
        record["upstream_default_branch"] = parent.get("default_branch") if isinstance(parent, dict) else None

        full_name = repo.get("full_name")
        fork_branch = repo.get("default_branch")
        upstream_full_name = parent.get("full_name") if isinstance(parent, dict) else None
        upstream_branch = parent.get("default_branch") if isinstance(parent, dict) else None

        try:
            if repo.get("discovery_error"):
                raise ValueError(repo["discovery_error"])
            if not isinstance(full_name, str) or not full_name.strip():
                raise ValueError("Missing or invalid repository full_name.")
            full_name = full_name.strip()
            if full_name.count("/") != 1 or not all(full_name.split("/", 1)):
                raise ValueError("Invalid repository full_name.")
            if not isinstance(fork_branch, str) or not fork_branch.strip():
                raise ValueError("Missing or invalid default branch.")
            if (
                not isinstance(upstream_full_name, str)
                or not upstream_full_name.strip()
                or upstream_full_name.count("/") != 1
                or not all(upstream_full_name.strip().split("/", 1))
                or not isinstance(upstream_branch, str)
                or not upstream_branch.strip()
            ):
                raise ValueError("Missing upstream branch information.")

            record["fork_full_name_arg"] = full_name
            record["upstream_full_name_arg"] = upstream_full_name.strip()
            record["fork_branch_arg"] = fork_branch.strip()
            record["upstream_branch_arg"] = upstream_branch.strip()

            diag = self.github.compare_upstream_diagnostic(
                fork_full_name=full_name,
                upstream_full_name=upstream_full_name.strip(),
                upstream_branch=upstream_branch.strip(),
                fork_branch=fork_branch.strip(),
                request_id=req_id,
            )
            comparison = diag.get("comparison") if isinstance(diag, dict) else None
            meta = diag.get("meta") if isinstance(diag, dict) else {}
            if not isinstance(meta, dict):
                meta = {}

            basehead = meta.get("basehead")
            record["compare_endpoint"] = meta.get("endpoint")
            record["basehead"] = basehead
            if isinstance(basehead, str) and "..." in basehead:
                base, head = basehead.split("...", 1)
                record["base"] = base
                record["head"] = head
            record["http_status"] = meta.get("http_status")
            record["request_start_time"] = meta.get("start_time")
            record["request_end_time"] = meta.get("end_time")
            record["duration_ms"] = meta.get("duration_ms")
            response_fields = meta.get("response_fields") if isinstance(meta.get("response_fields"), dict) else {}

            if meta.get("error") or not isinstance(comparison, dict):
                record["origin"] = "fresh_api_error"
                record["result_state"] = "UNVERIFIED"
                record["message"] = meta.get("error") or "Invalid comparison data returned by GitHub."
                record["raw_status"] = response_fields.get("status")
                record["ahead_by"] = response_fields.get("ahead_by")
                record["behind_by"] = response_fields.get("behind_by")
                record["total_commits"] = response_fields.get("total_commits")
                return record

            ahead_by = comparison.get("ahead_by")
            behind_by = comparison.get("behind_by")
            total_commits = comparison.get("total_commits")
            raw_status = comparison.get("status")
            record["raw_status"] = raw_status
            record["ahead_by"] = ahead_by
            record["behind_by"] = behind_by
            record["total_commits"] = total_commits

            if (
                isinstance(ahead_by, bool) or not isinstance(ahead_by, int) or ahead_by < 0
                or isinstance(behind_by, bool) or not isinstance(behind_by, int) or behind_by < 0
            ):
                record["origin"] = "fresh_api_invalid"
                record["result_state"] = "UNVERIFIED"
                record["message"] = "Invalid comparison counts returned by GitHub."
                return record

            if behind_by == 0 and ahead_by == 0:
                derived_status = "up-to-date"
            elif behind_by > 0 and ahead_by == 0:
                derived_status = "behind"
            elif ahead_by > 0 and behind_by == 0:
                derived_status = "ahead"
            else:
                derived_status = "diverged"

            record["origin"] = "fresh_api"
            record["result_state"] = "VERIFIED_FRESH"
            record["derived_status"] = derived_status
            record["message"] = "Fresh compare completed."
            return record
        except Exception as error:
            record["origin"] = "error"
            record["result_state"] = "UNVERIFIED"
            record["message"] = self._github_error_details(error)
            return record

    def _compare_fork(self, repo):
        """Validate fork metadata and compare its branch with its upstream."""
        if not isinstance(repo, dict):
            raise ValueError("Invalid repository data.")
        if repo.get("discovery_error"):
            raise ValueError(repo["discovery_error"])

        full_name = repo.get("full_name")
        fork_branch = repo.get("default_branch")
        parent = repo.get("parent")
        upstream_full_name = parent.get("full_name") if isinstance(parent, dict) else None
        upstream_branch = parent.get("default_branch") if isinstance(parent, dict) else None

        if not isinstance(full_name, str) or not full_name.strip():
            raise ValueError("Missing or invalid repository full_name.")
        full_name = full_name.strip()
        if full_name.count("/") != 1 or not all(full_name.split("/", 1)):
            raise ValueError("Invalid repository full_name.")
        if not isinstance(fork_branch, str) or not fork_branch.strip():
            raise ValueError("Missing or invalid default branch.")
        if (
            not isinstance(upstream_full_name, str)
            or not upstream_full_name.strip()
            or upstream_full_name.count("/") != 1
            or not all(upstream_full_name.strip().split("/", 1))
            or not isinstance(upstream_branch, str)
            or not upstream_branch.strip()
        ):
            raise ValueError("Missing upstream branch information.")

        comparison = self.github.compare_upstream(
            fork_full_name=full_name,
            upstream_full_name=upstream_full_name.strip(),
            upstream_branch=upstream_branch.strip(),
            fork_branch=fork_branch.strip(),
        )
        if not isinstance(comparison, dict):
            raise ValueError("Invalid comparison data returned by GitHub.")

        ahead_by = comparison.get("ahead_by")
        behind_by = comparison.get("behind_by")
        if (
            isinstance(ahead_by, bool)
            or not isinstance(ahead_by, int)
            or ahead_by < 0
            or isinstance(behind_by, bool)
            or not isinstance(behind_by, int)
            or behind_by < 0
        ):
            raise ValueError("Invalid comparison counts returned by GitHub.")

        return full_name, fork_branch.strip(), upstream_branch.strip(), ahead_by, behind_by

    @staticmethod
    def _github_error_details(error):
        response = getattr(error, "response", None)
        if response is None:
            return str(error)
        status = getattr(response, "status_code", None)
        detail = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = payload.get("message")
                doc = payload.get("documentation_url")
                errors = payload.get("errors")
                parts = []
                if isinstance(message, str) and message.strip():
                    parts.append(message.strip())
                if isinstance(errors, list) and errors:
                    parts.append(f"errors={errors}")
                if isinstance(doc, str) and doc.strip():
                    parts.append(f"docs={doc.strip()}")
                if parts:
                    detail = "; ".join(parts)
        except Exception:
            detail = None
        if detail:
            return f"HTTP {status}: {detail}" if status is not None else detail
        text = getattr(response, "text", "")
        if isinstance(text, str) and text.strip():
            snippet = text.strip().replace("\n", " ")[:300]
            return f"HTTP {status}: {snippet}" if status is not None else snippet
        return str(error)

    @staticmethod
    def _error_result(repo, error):
        full_name = (
            repo.get("full_name", "unknown")
            if isinstance(repo, dict)
            else "unknown"
        )
        return {
            "repository": full_name,
            "status": "error",
            "message": ForkSynchronizer._github_error_details(error),
        }

    @staticmethod
    def _ambiguous_result(repo, reason, error):
        full_name = (
            repo.get("full_name", "unknown")
            if isinstance(repo, dict)
            else "unknown"
        )
        details = ForkSynchronizer._github_error_details(error)
        return {
            "repository": full_name,
            "status": "ambiguous",
            "message": (
                f"Merge outcome is ambiguous: {reason}. {details} "
                "Preview again before retrying; no automatic retry was attempted."
            ),
        }

    @staticmethod
    def _own_commits_message(ahead_by, behind_by):
        """Say in plain words why a fork with its own commits is not synchronized."""
        def commits(count, kind):
            return f"{count} {kind} commit{'' if count == 1 else 's'}"

        if behind_by == 0:
            return (
                f"This fork has {commits(ahead_by, 'own')}. "
                "The original has nothing new, so there is nothing to sync."
            )
        return (
            f"This fork has {commits(ahead_by, 'own')} and the original has "
            f"{commits(behind_by, 'new')}. Not synced automatically, to protect your own work."
        )

    def preview_fork(self, repo):
        """Read-only status check for one fork; no synchronization request is sent."""
        try:
            full_name, _, _, ahead_by, behind_by = self._compare_fork(repo)
            if behind_by == 0 and ahead_by == 0:
                return {
                    "repository": full_name,
                    "status": "up-to-date",
                    "message": "No changes.",
                    "behind_by": 0,
                    "ahead_by": 0,
                }
            if behind_by > 0 and ahead_by == 0:
                return {
                    "repository": full_name,
                    "status": "behind",
                    "message": f"{behind_by} upstream commit(s) available.",
                    "behind_by": behind_by,
                    "ahead_by": ahead_by,
                }
            if ahead_by > 0 and behind_by == 0:
                return {
                    "repository": full_name,
                    "status": "ahead",
                    "message": self._own_commits_message(ahead_by, behind_by),
                    "behind_by": behind_by,
                    "ahead_by": ahead_by,
                }
            return {
                "repository": full_name,
                "status": "diverged",
                "message": self._own_commits_message(ahead_by, behind_by),
                "behind_by": behind_by,
                "ahead_by": ahead_by,
            }
        except (
            requests.exceptions.RequestException,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            if getattr(getattr(error, "response", None), "status_code", None) == 401:
                self.rejected_sign_in = error
            return self._error_result(repo, error)

    def preview_all(self, forks=None):
        """Discover and compare forks without changing any repository."""
        try:
            selected_forks = forks if forks is not None else self.get_forks()
        except (
            requests.exceptions.RequestException,
            ValueError,
            TypeError,
        ) as error:
            return [{
                "repository": "account",
                "status": "error",
                "message": str(error),
            }]

        return self._read_each(self.preview_fork, selected_forks)

    def sync_fork(self, repo):
        """Sync a fork only when its default branch is behind upstream and safe to update."""
        try:
            full_name, fork_branch, upstream_branch, ahead_by, behind_by = self._compare_fork(repo)
            if behind_by == 0 and ahead_by == 0:
                return {
                    "repository": full_name,
                    "status": "up-to-date",
                    "message": "No changes.",
                    "behind_by": 0,
                    "ahead_by": 0,
                }
            if ahead_by > 0 and behind_by == 0:
                return {
                    "repository": full_name,
                    "status": "ahead",
                    "message": self._own_commits_message(ahead_by, behind_by),
                    "behind_by": behind_by,
                    "ahead_by": ahead_by,
                }
            if behind_by > 0 and ahead_by > 0:
                return {
                    "repository": full_name,
                    "status": "diverged",
                    "message": self._own_commits_message(ahead_by, behind_by),
                    "behind_by": behind_by,
                    "ahead_by": ahead_by,
                }
            if behind_by <= 0:
                return {
                    "repository": full_name,
                    "status": "up-to-date",
                    "message": "No synchronized refresh required.",
                    "behind_by": behind_by,
                    "ahead_by": ahead_by,
                }

            try:
                merge = self.github.merge_upstream(full_name, fork_branch)
            except requests.exceptions.Timeout as error:
                return self._ambiguous_result(
                    repo, "the merge-upstream request timed out", error
                )
            except requests.exceptions.HTTPError as error:
                response = getattr(error, "response", None)
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int) and status_code >= 500:
                    return self._ambiguous_result(
                        repo, f"GitHub returned HTTP {status_code}", error
                    )
                raise
            if isinstance(merge, dict) and merge.get("merge_type") == "none":
                return self._nothing_merged_result(repo)
            return {
                "repository": full_name,
                "status": "synced",
                "message": f"Synced {behind_by} upstream commits.",
                "behind_by": behind_by,
                "ahead_by": ahead_by,
            }
        except requests.exceptions.HTTPError as error:
            status_code = error.response.status_code if error.response is not None else None
            full_name = repo.get("full_name", "unknown") if isinstance(repo, dict) else "unknown"
            return {
                "repository": full_name,
                "status": "conflict" if status_code == 409 else "error",
                "message": self._github_error_details(error),
            }
        except (
            requests.exceptions.RequestException,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            return self._error_result(repo, error)

    def _nothing_merged_result(self, repo):
        """Report the real state after GitHub accepted a merge but changed nothing."""
        current = self.preview_fork(repo)
        if current["status"] != "behind":
            return current
        return {
            **current,
            "status": "error",
            "message": (
                "GitHub reported nothing to merge, but the fork is still "
                f"{current['behind_by']} upstream commit(s) behind."
            ),
        }

    def sync_all(self, forks=None, dry_run=False, on_result=None):
        """Process each fork independently so one failure cannot stop others.

        on_result is called without arguments after every processed fork.
        """
        try:
            selected_forks = forks if forks is not None else self.get_forks()
        except (
            requests.exceptions.RequestException,
            ValueError,
            TypeError,
        ) as error:
            return [{
                "repository": "account",
                "status": "error",
                "message": str(error),
            }]

        if dry_run:
            return [
                {
                    "repository": repo.get("full_name", "unknown"),
                    "status": "dry-run",
                    "message": "Would synchronize fork with upstream.",
                }
                for repo in selected_forks
                if isinstance(repo, dict)
            ]

        results = []
        for repository in selected_forks:
            try:
                results.append(self.sync_fork(repository))
            except Exception as error:
                results.append(self._error_result(repository, error))
            if on_result is not None:
                on_result()
        return results
