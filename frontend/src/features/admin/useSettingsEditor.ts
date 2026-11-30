import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { adminApi } from "../../api/admin";
import { ApiError } from "../../api/client";
import type { RuntimeSettings } from "../../api/types";

export const settingsKey = ["admin", "settings"] as const;
type Problem = { field: string; message: string };

/**
 * The runtime-settings editor shared by Settings and RAG pipeline: a local draft over the saved
 * settings, a live server-side check of the draft (no save), and a versioned save (§11.4).
 */
export function useSettingsEditor() {
  const qc = useQueryClient();
  const saved = useQuery({ queryKey: settingsKey, queryFn: adminApi.settings });
  // Local edits; null means "no edits yet", so the draft is the saved settings.
  const [edits, setDraft] = useState<RuntimeSettings | null>(null);
  const draft = edits ?? saved.data?.settings ?? null;
  const [notice, setNotice] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);

  const preview = useQuery({
    queryKey: [...settingsKey, "preview", draft],
    queryFn: () => adminApi.previewSettings(saved.data!.version, draft!),
    enabled: !!draft && !!saved.data,
    placeholderData: (prev) => prev,
  });

  const save = useMutation({
    mutationFn: () => adminApi.saveSettings(saved.data!.version, draft!),
    onSuccess: (data) => {
      qc.setQueryData(settingsKey, data);
      void qc.invalidateQueries({ queryKey: ["admin", "techniques"] });
      setDraft(data.settings);
      setProblems([]);
      setNotice("Saved. The new settings apply from the next message.");
    },
    onError: (err) => {
      setNotice(null);
      if (err instanceof ApiError && err.code === "invalid_settings") {
        setProblems((err.details?.problems as Problem[]) ?? []);
      }
      if (err instanceof ApiError && err.code === "settings_conflict") {
        void qc.invalidateQueries({ queryKey: settingsKey });
        setDraft(null);
      }
    },
  });

  const set = <K extends keyof RuntimeSettings>(key: K, value: RuntimeSettings[K]) => {
    setNotice(null);
    setDraft((d) => {
      const base = d ?? saved.data?.settings;
      return base ? { ...base, [key]: value } : null;
    });
  };
  /** Several fields at once (presets, "apply this run's settings"). */
  const patch = (values: Partial<RuntimeSettings>) => {
    setNotice(null);
    setDraft((d) => {
      const base = d ?? saved.data?.settings;
      return base ? { ...base, ...values } : null;
    });
  };
  const fieldProblems = (field: keyof RuntimeSettings) =>
    [...problems, ...(preview.data?.problems ?? [])].filter((p) => p.field === field).map((p) => p.message);
  const dirty = useMemo(() => JSON.stringify(draft) !== JSON.stringify(saved.data?.settings), [draft, saved.data]);
  const blocking = (preview.data?.problems ?? []).length > 0;
  const discard = () => {
    setDraft(null);
    setProblems([]);
  };

  return { saved, draft, preview, save, set, patch, fieldProblems, dirty, blocking, notice, discard };
}
