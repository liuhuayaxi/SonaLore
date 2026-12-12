class Sonalore < Formula
  desc "Local-first workspace for lecture recordings, transcripts and course notes"
  homepage "https://github.com/liuhuayaxi/SonaLore"
  url "https://github.com/liuhuayaxi/SonaLore.git", revision: "981fb48a63df4e86cd86adf37f2a68706051e0ac"
  version "2026.12.12"
  license "PolyForm-Noncommercial-1.0.0"

  depends_on "node"
  depends_on "uv"
  depends_on arch: :arm64
  depends_on :macos

  def install
    libexec.install "app.py", "sonalore_app", "sharingnotes_local", "prompts", "static", "scripts",
                    "packaging", "LICENSE", "README.md", "requirements.lock", "requirements-core.lock",
                    "requirements-knowledge.lock", "start_sonalore.command", "stop_sonalore.command"
    bin.write_exec_script libexec/"packaging/sonalore"
  end

  test do
    assert_match "SonaLore", shell_output("#{bin}/sonalore data")
  end
end
