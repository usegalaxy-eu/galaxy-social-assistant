import os
from datetime import datetime, timedelta
from urllib.parse import quote

import requests
import yaml
from github import Github, GithubException


class utils:
    def __init__(self, bot_path, item_type):
        self.bot_path = bot_path
        self.item_type = item_type

        config_file = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                os.environ.get("CONFIG_FILE", "config.yml"),
            )
        )
        with open(config_file, "r") as file:
            configs = yaml.safe_load(file)

        if configs is None:
            raise ValueError("No config found in the file")

        self.configs = configs
        self.list = configs.get(self.item_type, [])
        if not self.list:
            print(f"No {self.item_type} found in the config file")
            return

        errors = []
        for item in self.list:
            if item.get("media") is None:
                errors.append(
                    f"No media found in the config file for {item} in {self.item_type}"
                )
            if item.get("format") is None:
                errors.append(
                    f"No format found in the config file for {item} in {self.item_type}"
                )
        if errors:
            raise ValueError("\n".join(errors))

        self.start_date = None
        days = os.environ.get("DAYS")
        if days:
            self.start_date = datetime.now().date() - timedelta(days=int(days))
            print(f"Processing items since {self.start_date}.")

        self.dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"
        if self.dry_run:
            print("Running in dry-run mode: no files or pull requests will be created, existing PRs won't be checked")
            self.repo = None
            self.update_existing_pr = False
            self.existing_prs = []
            return

        access_token = os.environ.get("GALAXY_SOCIAL_BOT_TOKEN")
        repo_name = os.environ.get("REPO")
        g = Github(access_token)
        self.repo = g.get_repo(repo_name)

        self.update_existing_pr = os.environ.get("UPDATE", "false").lower() == "true"
        if self.update_existing_pr:
            # Use self.repo.get_pulls to fetch all pull requests directly from the repository
            # when update mode is enabled, as it provides detailed PR information.
            self.existing_prs = self.repo.get_pulls(state="all", base="main")
        else:
            # Use g.search_issues to search for pull requests when not in update mode,
            # as we only need to check for existing PRs based on the bot path and pr title.
            self.existing_prs = g.search_issues(
                f"repo:{repo_name} is:pr base:main head:{self.bot_path}"
            )

    def get_config(self, item_type):
        return self.configs.get(item_type) or []

    def process_entry(self, entry):
        title = entry.get("title")
        config = entry.get("config")
        date = entry.get("date")
        rel_file_path = entry.get("rel_file_path")
        formatted_text = entry.get("formatted_text")
        link = entry.get("link")

        file_path = f"{self.bot_path}/{rel_file_path}"

        if self.start_date and date < self.start_date:
            print(f"Skipping as it is older: {title}")
            return False

        if self.dry_run:
            for group_name, media_list in config.get("media", {}).items():
                config_dict = {"media": media_list}
                for key in ["mentions", "hashtags"]:
                    for media in media_list:
                        if config.get(key) and config[key].get(media):
                            config_dict.setdefault(key, {})[media] = config[key][media]
                md_config = yaml.dump(config_dict, sort_keys=False)
                print(f"[dry-run] Would create {file_path}-{group_name}.md")
                print(f"[dry-run] ---\n{md_config}---\n{formatted_text}")
            return True

        existing_pr_issue = None
        for pr in self.existing_prs:
            if link.lower() in pr.title.lower():
                existing_pr_issue = pr
                break
        existing_files = []
        if existing_pr_issue:
            if self.update_existing_pr and existing_pr_issue.state == "open":
                print(f"Updating existing PR for {title}")
                branch_name = existing_pr_issue.head.ref
                existing_files = existing_pr_issue.get_files()
            else:
                print(f"Skipping as file already exists: {file_path} for {title}")
                return False
        else:
            print(f"Processing {file_path} from {title}")
            branch_name = (
                f"{file_path}-update-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            )
            self.repo.create_git_ref(
                ref=f"refs/heads/{branch_name}",
                sha=self.repo.get_branch("main").commit.sha,
            )

        new_files = []
        for group_name, media_list in config.get("media", {}).items():
            config_dict = {"media": media_list}
            for key in ["mentions", "hashtags"]:
                for media in media_list:
                    if config.get(key) and config[key].get(media):
                        if key not in config_dict:
                            config_dict[key] = {}
                        config_dict[key][media] = config[key][media]

            md_config = yaml.dump(config_dict, sort_keys=False)
            md_content = f"---\n{md_config}---\n{formatted_text}"

            for existing_file in existing_files:
                existing_filename = existing_file.filename
                if group_name in existing_filename:
                    file_on_repo = self.repo.get_contents(
                        existing_filename, ref=branch_name
                    )
                    current_content = file_on_repo.decoded_content.decode("utf-8")
                    if current_content.strip() != md_content.strip():
                        self.repo.update_file(
                            path=existing_filename,
                            message=f"Update {title} for {', '.join(media_list)}",
                            content=md_content,
                            sha=existing_file.sha,
                            branch=branch_name,
                        )
                        print(f"Updated existing file: {existing_filename} for {title}")
                    else:
                        print(
                            f"No change detected in {existing_filename}, skipping update."
                        )
                    break
            else:
                new_files.append((f"{file_path}-{group_name}.md", media_list))
                self.repo.create_file(
                    path=new_files[-1][0],
                    message=f"Add {title} for {', '.join(media_list)}",
                    content=md_content,
                    branch=branch_name,
                )

        if not existing_files:
            pr_title = f"📢 New Post: {link}"
            pr_body = f"🤖 New post added [{title}]({link})"
            if entry.get("authors"):
                mentions = " ".join(f"@{author}" for author in entry["authors"])
                pr_body += f"\n\ncc: {mentions} please review."

            try:
                pr = self.repo.create_pull(
                    title=pr_title,
                    body=pr_body,
                    base="main",
                    head=branch_name,
                )
                print(f"PR created: {pr.html_url}")
            except GithubException as e:
                self.repo.get_git_ref(f"heads/{branch_name}").delete()
                print(
                    f"Error in creating PR: {e.data.get('errors')[0].get('message')}\nRemoving branch {branch_name}"
                )
                return False

            post_creator = self.configs.get("post_creator")
            if post_creator:
                # the links need the PR number, so they are added once the PR exists
                links = "\n".join(
                    f"- [{', '.join(media_list)}]({post_creator}?pr={pr.number}&file={quote(path, safe='')})"
                    for path, media_list in new_files
                )
                try:
                    pr.edit(
                        body=f"{pr_body}\n\n✏️ Change the text in the Post Creator:\n{links}"
                    )
                # an HTTP or network error, a timeout too, only loses the links: the PR is already made
                except (GithubException, requests.RequestException) as e:
                    print(f"Could not add the Post Creator links to {pr.html_url}: {e}")
            return True
