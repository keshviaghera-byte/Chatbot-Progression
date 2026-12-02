#!/usr/bin/env bash
# Back up the production stack (docs/operations.md): the database (pg_dump, custom format) and the uploaded
# files (the uploads volume), with a manifest and SHA-256 checksums.
#
#   scripts/backup.sh [reason]        -> backups/<project>/<UTC time>-<reason>/
#
# deploy.sh runs it before every deploy and rollback (owner decision: backups before deploys only).
# Run it by hand any time; copy backups/ off the machine yourself (docs/operations.md shows how).
# The stack keeps running: pg_dump reads a consistent snapshot.
source "$(dirname "$0")/lib-prod.sh"

reason="$(printf '%s' "${1:-manual}" | tr -c 'A-Za-z0-9._-' '-')"
stamp="$(date -u +%Y%m%d-%H%M%S)"
dir="backups/$PROJECT/$stamp-$reason"
mkdir -p "$dir"
user="${POSTGRES_USER:-assistant}"

"${C[@]}" ps --status running --services 2>/dev/null | grep -qx db || die "the database container is not running"

echo "backing up to $dir"
"${C[@]}" exec -T db pg_dump -U "$user" -d assistant -Fc --no-owner > "$dir/assistant.dump"
[ -s "$dir/assistant.dump" ] || die "pg_dump produced an empty file"

volume="${PROJECT}_uploads"
if docker volume inspect "$volume" >/dev/null 2>&1; then
  docker run --rm -v "$volume:/data:ro" -v "$ROOT/$dir:/out" alpine:3.22 \
    tar czf /out/uploads.tar.gz -C /data .
else
  echo "no uploads volume ($volume): skipping files"
fi

sql() { "${C[@]}" exec -T db psql -U "$user" -d assistant -tAc "$1" | tr -d '\r'; }
{
  echo "created_at=$(date -u +%FT%TZ)"
  echo "project=$PROJECT"
  echo "app_version=$(current_version)"
  echo "reason=$reason"
  echo "alembic_revision=$(sql 'select version_num from alembic_version')"
  echo "users=$(sql 'select count(*) from users')"
  echo "conversations=$(sql 'select count(*) from conversations')"
  echo "messages=$(sql 'select count(*) from messages')"
  echo "documents=$(sql 'select count(*) from documents')"
  echo "chunks=$(sql 'select count(*) from document_chunks')"
} > "$dir/manifest.txt"

( cd "$dir" && sha256sum assistant.dump $( [ -f uploads.tar.gz ] && echo uploads.tar.gz ) manifest.txt > SHA256SUMS )
echo "done: $(du -sh "$dir" | cut -f1) in $dir"
cat "$dir/manifest.txt"
