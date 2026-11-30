import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { adminApi } from "../../../api/admin";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Banner, ErrorText, PageTitle } from "../AdminLayout";
import { Field } from "../fields";

/** Test sets written by admins: questions with answer keys about YOUR documents. */
export function EvalDatasetsPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const datasets = useQuery({ queryKey: ["admin", "eval-datasets"], queryFn: adminApi.evalDatasets });
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () => adminApi.createEvalDataset({ name: name.trim(), description }),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["admin", "eval-datasets"] });
      navigate(`/admin/evals/datasets/${d.id}`);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };

  return (
    <div>
      <Link to="/admin/evals" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> Evaluations
      </Link>
      <PageTitle
        title="Test sets"
        description="Questions your customers ask, each with where the answer is and what a correct answer says. Evaluations then score the assistant on YOUR documents."
      />
      <Banner>
        Built in: <strong>Kartivo</strong> (122 questions about a fictional shop, with its own documents). Your own test sets run against a
        copy of your current knowledge base, so their results change when the documents change; each run records which documents it used.
      </Banner>
      <ErrorText error={datasets.error} />
      <ul className="mb-6 divide-y rounded-lg border" data-testid="eval-datasets">
        {(datasets.data?.items ?? []).map((d) => (
          <li key={d.id} className="flex items-center justify-between gap-3 p-3">
            <div>
              <Link to={`/admin/evals/datasets/${d.id}`} className="font-medium hover:underline">{d.name}</Link>
              <div className="text-xs text-muted-foreground">{d.case_count} questions{d.description && ` · ${d.description}`}</div>
            </div>
          </li>
        ))}
        {datasets.data && !datasets.data.items.length && <li className="p-3 text-sm text-muted-foreground">No test sets yet.</li>}
      </ul>
      <form onSubmit={submit} className="space-y-3 rounded-lg border p-4">
        <h3 className="font-medium">New test set</h3>
        <Field label="Name">
          <Input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder="e.g. Top 30 customer questions" />
        </Field>
        <Field label="Description (optional)">
          <Input value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <Button type="submit" disabled={!name.trim() || create.isPending}>
          <Plus className="size-4" /> Create test set
        </Button>
        <ErrorText error={create.error} />
      </form>
    </div>
  );
}
