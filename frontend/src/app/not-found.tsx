import Link from "next/link";

export default function NotFound() {
  return (
    <main className="content">
      <div className="card" style={{ maxWidth: "520px", margin: "3rem auto" }}>
        <div className="state">
          <div className="state-title">Page not found</div>
          <p className="state-text">
            That page does not exist in this build of Draven.
          </p>
          <Link href="/" className="btn btn-primary">
            Back to dashboard
          </Link>
        </div>
      </div>
    </main>
  );
}
