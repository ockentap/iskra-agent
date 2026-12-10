# shellcheck shell=sh
# Installed as /etc/profile.d/iskra.sh. Debian's /etc/profile resets PATH for
# every login shell (`bash -l`, `docker exec <c> bash -l`, ssh, the terminal
# tool's background `bash -lic`), dropping the image's ENV PATH dirs, so bare
# `iskra` exits 127 there. Put them back in the ENV PATH order; dirs a login
# PATH already lists keep their position.
for __iskra_p in /opt/data/.local/bin /opt/iskra/.venv/bin /opt/iskra/bin /opt/hermes/.venv/bin /opt/hermes/bin; do  # shape:keep-legacy
    case ":$PATH:" in
        *":$__iskra_p:"*) ;;
        *) PATH="$__iskra_p:$PATH" ;;
    esac
done
unset __iskra_p
export PATH
