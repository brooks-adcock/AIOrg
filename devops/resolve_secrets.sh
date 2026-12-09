#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
USAGE_MSG="Usage: devops/resolve_secrets.sh ENVIRONMENT"

environment="${1:-}"
if [[ -z "$environment" ]]; then
    echo "$USAGE_MSG" >&2
    exit 2
fi

if ! [[ "$environment" =~ ^[A-Za-z0-9_-]+$ ]]; then
    echo "$USAGE_MSG" >&2
    exit 2
fi

env_file="$SCRIPT_DIR/$environment/.env"
if [[ ! -f "$env_file" ]]; then
    echo "Missing .env for environment: $environment" >&2
    exit 1
fi

KEY_PATTERN='^[A-Za-z_][A-Za-z0-9_]*$'

isDashlaneValue() {
    local value="$1"
    if [[ "$value" =~ ^dl://[^[:space:]]+$ ]]; then
        return 0
    fi
    if [[ "$value" =~ ^\{\{[[:space:]]*dl://[^}]+[[:space:]]*\}\}$ ]]; then
        return 0
    fi
    return 1
}

normalizeDashlaneValue() {
    local value="$1"
    if [[ "$value" =~ ^\{\{[[:space:]]*(dl://[^}]+)[[:space:]]*\}\}$ ]]; then
        local inner="${BASH_REMATCH[1]}"
        inner="${inner#"${inner%%[![:space:]]*}"}"
        inner="${inner%"${inner##*[![:space:]]}"}"
        printf '%s' "$inner"
        return 0
    fi
    printf '%s' "$value"
}

stripWrappingQuotes() {
    local value="$1"
    local len="${#value}"
    if [[ "$len" -lt 2 ]]; then
        printf '%s' "$value"
        return 0
    fi
    local first_char="${value:0:1}"
    local last_char="${value:$((len - 1)):1}"
    if [[ "$first_char" == "$last_char" && ( "$first_char" == "'" || "$first_char" == '"' ) ]]; then
        printf '%s' "${value:1:$((len - 2))}"
        return 0
    fi
    printf '%s' "$value"
}

keys=()
values=()
is_any_dashlane=0

while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"

    trimmed_line="$line"
    trimmed_line="${trimmed_line#"${trimmed_line%%[![:space:]]*}"}"
    if [[ -z "$trimmed_line" ]]; then
        continue
    fi
    if [[ "${trimmed_line:0:1}" == '#' ]]; then
        continue
    fi

    if [[ "$line" =~ ^[[:space:]]*export[[:space:]]+(.+)$ ]]; then
        line="${BASH_REMATCH[1]}"
    fi

    if [[ ! "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
        echo "Invalid line in .env (expected KEY=VALUE)" >&2
        exit 1
    fi

    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"

    if ! [[ "$key" =~ $KEY_PATTERN ]]; then
        echo "Invalid key in .env: $key" >&2
        exit 1
    fi

    value="$(stripWrappingQuotes "$value")"

    trimmed_value="$value"
    trimmed_value="${trimmed_value#"${trimmed_value%%[![:space:]]*}"}"
    trimmed_value="${trimmed_value%"${trimmed_value##*[![:space:]]}"}"

    if isDashlaneValue "$trimmed_value"; then
        is_any_dashlane=1
        value="$(normalizeDashlaneValue "$trimmed_value")"
    fi

    keys+=("$key")
    values+=("$value")
done < "$env_file"

if [[ "$is_any_dashlane" -eq 1 ]]; then
    if ! command -v dcli >/dev/null 2>&1; then
        echo "Dashlane reference found but dcli is not on PATH" >&2
        exit 1
    fi

    # Prefer `dcli read` over `dcli exec -- bash -c …`. Current dcli wraps the
    # latter in `sh -c` without quoting, which breaks multi-statement scripts.
    index=0
    while [[ "$index" -lt "${#keys[@]}" ]]; do
        value="${values[$index]}"
        if isDashlaneValue "$value"; then
            if ! resolved="$(dcli read "$value")"; then
                echo "Failed to resolve Dashlane reference for ${keys[$index]}: $value" >&2
                exit 1
            fi
            # Trim trailing whitespace/newlines from dcli output.
            resolved="${resolved%"${resolved##*[![:space:]]}"}"
            if [[ -z "$resolved" || "$resolved" == dl://* ]]; then
                echo "Dashlane reference unresolved for ${keys[$index]}: $value" >&2
                exit 1
            fi
            values[$index]="$resolved"
        fi
        index=$((index + 1))
    done
fi

index=0
while [[ "$index" -lt "${#keys[@]}" ]]; do
    printf 'export %s=%q\n' "${keys[$index]}" "${values[$index]}"
    index=$((index + 1))
done
