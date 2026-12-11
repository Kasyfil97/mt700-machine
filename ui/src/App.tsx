import { useState } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
import { getUser, setUser } from "./api";
import Admin from "./pages/Admin";
import JobDetail from "./pages/JobDetail";
import Jobs from "./pages/Jobs";
import Upload from "./pages/Upload";

export default function App() {
  const [user, setUserState] = useState(getUser());
  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">TM</span>
          <div>
            <div className="brand-name">Trade Machine</div>
            <div className="brand-sub">Validasi dokumen LC · UCP 600 / ISBP 745</div>
          </div>
        </div>
        <nav>
          <NavLink to="/" end>Upload</NavLink>
          <NavLink to="/jobs">Riwayat</NavLink>
          <NavLink to="/admin">Knowledge</NavLink>
        </nav>
        <label className="user">
          Pengguna
          <input
            value={user}
            onChange={(e) => {
              setUserState(e.target.value);
              setUser(e.target.value);
            }}
          />
        </label>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Upload />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/jobs/:id" element={<JobDetail />} />
          <Route path="/admin" element={<Admin />} />
        </Routes>
      </main>
    </div>
  );
}
