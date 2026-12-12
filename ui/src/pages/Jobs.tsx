import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type JobSummary } from "../api";
import { Counts, fmtDate } from "../components";

export default function Jobs() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () => api.listJobs().then(setJobs).catch((e) => setError(e.message));
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  return (
    <div className="page">
      <h1>Riwayat pemeriksaan</h1>
      {error && <div className="alert">{error}</div>}
      {!jobs ? <p className="muted">Memuat…</p> : jobs.length === 0 ? (
        <p className="muted">Belum ada pemeriksaan. <Link to="/">Mulai yang pertama</Link>.</p>
      ) : (
        <table className="table">
          <thead>
            <tr><th>Dibuat</th><th>Referensi</th><th>Oleh</th><th>File</th><th>Status</th><th>Temuan</th><th>Versi aturan</th></tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id}>
                <td><Link to={`/jobs/${j.id}`}>{fmtDate(j.created_at)}</Link></td>
                <td>{j.reference || <span className="muted">{j.id.slice(0, 8)}</span>}</td>
                <td>{j.created_by}</td>
                <td>{j.file_count}</td>
                <td><span className={`pill pill-${j.status.toLowerCase()}`}>{j.status}</span></td>
                <td><Counts counts={j.finding_counts} /></td>
                <td className="mono">{j.bundle_version}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
