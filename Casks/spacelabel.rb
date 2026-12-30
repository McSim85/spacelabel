cask "spacelabel" do
  version "1.2.1"
  # PLACEHOLDER sha256 -> this cask is NOT installable until the first signed-.app
  # release. The release pipeline (publish.yml `update-cask`) PR-bumps `version` + this
  # `sha256` (of the zipped, ad-hoc-signed spacelabel.app asset) when that release is cut;
  # `brew install --cask` only works once THAT bump PR is merged to the default branch.
  # Until then, build + install the bundle locally with `tools/build_app.sh`.
  sha256 "ec91ac9592e1c92b9891d45109a58ff96aefaf24dd2447d5e038c6ff70558996"

  url "https://github.com/McSim85/spacelabel/releases/download/v#{version}/spacelabel-#{version}.zip",
      verified: "github.com/McSim85/spacelabel/"
  name "spacelabel"
  desc "Label Spaces (virtual desktops) by their stable UUID, reorder-proof"
  homepage "https://github.com/McSim85/spacelabel"

  # `publish.yml`'s `update-cask` job already PR-bumps version+sha256 on each release; this
  # lets `brew livecheck` independently detect a new GitHub release (cookbook best-practice).
  livecheck do
    url :url
    strategy :github_latest
  end

  # Verified on macOS 26 "Tahoe" (private CGS reads). The ad-hoc build is arm64-only
  # for now; universal2 + Developer-ID notarization are a deferred follow-on.
  depends_on macos: :tahoe
  depends_on arch: :arm64

  app "spacelabel.app"
  # Expose the CLI on PATH via the bundle's shim (Contents/Resources/spacelabel), NOT the
  # py2app stub directly: a stub invoked through a symlink resolves @executable_path to the
  # symlink's dir and can't find its embedded Python. The shim execs the stub by absolute
  # path. Same bundle, one dev.mcsim.spacelabel identity for both agent and CLI.
  binary "#{appdir}/spacelabel.app/Contents/Resources/spacelabel"

  # The login agent is managed by `spacelabel install` (it writes the LaunchAgent plist).
  # On uninstall just STOP it: `quit:` (clean exit; KeepAlive=SuccessfulExit:false won't
  # relaunch it) + `signal: TERM` as a force-stop fallback. Both act on the user's own
  # process, so NEITHER needs sudo.
  #
  # NOTE: Homebrew runs `signal:` ONLY on plain `brew uninstall`, NOT on `brew upgrade`
  # (it's skipped there unless `on_upgrade: :signal`). So on UPGRADE the lone clean `quit:`
  # is what stops the old agent. We deliberately do NOT add `on_upgrade: :signal`: the agent
  # has no SIGTERM handler, so a signal-kill is a non-zero exit that KeepAlive would treat as
  # a crash and relaunch. The race that remains (launchd + brew "Reopen" briefly both start an
  # agent on upgrade) is instead made harmless agent-side -- the lock loser exits 0 so
  # KeepAlive never loops (item AB / `_acquire_single_instance_lock`). We also deliberately
  # avoid `launchctl:` here -- see below.
  #
  # Deliberately NO `launchctl:` and NO plist `trash:` here:
  #   * `launchctl:` makes Homebrew run `launchctl` under `sudo` (it always does a root pass
  #     to catch a /Library/LaunchDaemons system daemon) -> a password prompt on every
  #     upgrade/uninstall. spacelabel is only ever a USER agent (gui/$UID), which `quit:` +
  #     `signal:` already stop without root.
  #   * the plist is a runtime artifact of `spacelabel install`, so trashing it lives in `zap`
  #     (below). Homebrew runs THIS `uninstall` stanza on every `brew upgrade` too (to remove
  #     the old version), so trashing the plist here would drop the login item on each upgrade
  #     and force a re-`spacelabel install`. Leaving it preserves the (path-stable) login item
  #     across upgrades; `brew uninstall --zap` or `spacelabel uninstall` removes it.
  uninstall quit:   "dev.mcsim.spacelabel",
            signal: ["TERM", "dev.mcsim.spacelabel"]

  # `brew uninstall --zap` deep-clean. The data side mirrors `spacelabel uninstall --purge`
  # (install.purge_targets) rather than nuking the whole data dir:
  #   * stop the agent FIRST (quit/signal -- no `launchctl:`, which would sudo-prompt) so the
  #     store is never trashed out from under a running instance whose agent.lock still guards
  #     single-instance startup;
  #   * trash only spacelabel-OWNED files in Application Support (config/labels/displays +
  #     their .lock + agent.lock + leaked "<json>.<rand>.tmp" temps) so a foreign file a
  #     user kept there (e.g. an alternate --config) survives, plus the dedicated caches/logs;
  #   * `rmdir` the data dir LAST — removed only if it is now empty (preserves foreign files).
  # Completions are BEST-EFFORT only — NOT full parity with `uninstall --purge`: a static
  # cask can only trash the well-known DEFAULT paths (zsh ~/.zfunc/_spacelabel, fish, bash).
  # `completion install` may instead write to a $fpath dir, $XDG_CONFIG_HOME, $XDG_DATA_HOME,
  # or $BASH_COMPLETION_USER_DIR; those can't be enumerated statically and will be left
  # behind. To remove them, run `spacelabel uninstall --purge` (which resolves them at
  # runtime) BEFORE `brew uninstall` — afterwards the `spacelabel` CLI is gone.
  zap quit:   "dev.mcsim.spacelabel",
      signal: ["TERM", "dev.mcsim.spacelabel"],
      trash:  [
        "~/.config/fish/completions/spacelabel.fish",
        "~/.local/share/bash-completion/completions/spacelabel",
        "~/.zfunc/_spacelabel",
        "~/Library/Application Support/spacelabel/agent.lock",
        "~/Library/Application Support/spacelabel/config.json",
        "~/Library/Application Support/spacelabel/config.json.*.tmp",
        "~/Library/Application Support/spacelabel/config.json.lock",
        "~/Library/Application Support/spacelabel/displays.json",
        "~/Library/Application Support/spacelabel/displays.json.*.tmp",
        "~/Library/Application Support/spacelabel/displays.json.lock",
        "~/Library/Application Support/spacelabel/labels.json",
        "~/Library/Application Support/spacelabel/labels.json.*.tmp",
        "~/Library/Application Support/spacelabel/labels.json.lock",
        "~/Library/Application Support/spacelabel/state.json",
        "~/Library/Application Support/spacelabel/state.json.*.tmp",
        "~/Library/Application Support/spacelabel/state.json.lock",
        "~/Library/Caches/spacelabel",
        "~/Library/LaunchAgents/dev.mcsim.spacelabel.plist",
        "~/Library/Logs/spacelabel",
      ],
      rmdir:  "~/Library/Application Support/spacelabel"

  caveats <<~CAVEATS
    spacelabel ships ad-hoc-signed (no Apple Developer account yet). After install:
      * run `spacelabel install` to start the menu-bar agent at login;
      * run `spacelabel completion install` to enable shell tab-completion
        (zsh/bash/fish) -- Homebrew casks can't install completions automatically;
      * to enable click-to-switch on macOS 26, grant Accessibility to "spacelabel"
        under System Settings -> Privacy & Security -> Accessibility. Click-to-switch
        is not available on macOS 27.3 yet.
    An ad-hoc signature's cdhash changes each release, so the Accessibility grant must
    be re-approved after an upgrade. If first launch is blocked by Gatekeeper:
    right-click -> Open, or `xattr -dr com.apple.quarantine "#{appdir}/spacelabel.app"`.
  CAVEATS
end
