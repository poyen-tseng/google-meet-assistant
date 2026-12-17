// MeetNotesToWord: 會議筆記.md / YYYY-MM-DD_會議筆記_*.md -> 同名 .docx (needs Microsoft Word; no Python/PowerShell needed)
// Usage: MeetNotesToWord.exe "<day folder or .md file>" [--no-open]
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;

class MeetNotesToWord
{
    static string folder;
    static List<string> images = new List<string>();
    static bool noOpen;

    static int Fail(string msg)
    {
        Console.ForegroundColor = ConsoleColor.Red; Console.WriteLine(msg); Console.ResetColor();
        if (!noOpen) { Console.WriteLine("按 Enter 關閉"); Console.ReadLine(); }
        return 1;
    }

    static string Esc(string s) { return s.Replace("&", "&amp;").Replace("<", "&lt;").Replace(">", "&gt;").Replace("\"", "&quot;"); }

    static string Inline(string s)
    {
        s = Esc(s);
        s = Regex.Replace(s, "`([^`]+)`", "<code>$1</code>");
        s = Regex.Replace(s, @"\*\*(.+?)\*\*", "<b>$1</b>");
        s = Regex.Replace(s, @"(?<![\*\w])\*(?!\s)(.+?)(?<!\s)\*(?![\*\w])", "<i>$1</i>");
        s = Regex.Replace(s, @"\[([^\]]+)\]\(([^)\s]+)\)", "<a href=\"$2\">$1</a>");
        return s;
    }

    static string ImgUri(string src)
    {
        if (Regex.IsMatch(src, "^(https?|file):")) return src;
        string p = Path.IsPathRooted(src) ? src : Path.Combine(folder, src.Replace('/', '\\'));
        return new Uri(p).AbsoluteUri;
    }

    static string ToHtml(string[] lines)
    {
        var html = new StringBuilder();
        html.Append("<html><head><meta charset=\"utf-8\"><style>body{font-family:\"Microsoft JhengHei\",sans-serif;font-size:11pt} code{font-family:Consolas;background:#f2f2f2} h1{font-size:18pt} h2{font-size:15pt} h3{font-size:13pt}</style></head><body>");
        var stack = new Stack<string>();
        bool para = false;
        Action closePara = () => { if (para) { html.Append("</p>"); para = false; } };
        Action<int> closeLists = (depth) => { while (stack.Count > depth) html.Append("</li></" + stack.Pop() + ">"); };
        Match m;
        foreach (string raw in lines)
        {
            string line = raw.TrimEnd();
            if (line.Trim().Length == 0) { closePara(); continue; }
            if ((m = Regex.Match(line, @"^(#{1,6})\s+(.*)$")).Success)
            { closePara(); closeLists(0); int n = m.Groups[1].Length; html.Append("<h" + n + ">" + Inline(m.Groups[2].Value) + "</h" + n + ">"); continue; }
            if (Regex.IsMatch(line, @"^\s*(-{3,}|\*{3,})\s*$")) { closePara(); closeLists(0); html.Append("<hr/>"); continue; }
            if ((m = Regex.Match(line, @"^\s*!\[([^\]]*)\]\(\s*(?:<([^<>\r\n]+)>|([^<>\r\n]+?))\s*\)\s*$")).Success)
            {
                closePara(); closeLists(0);
                string src = m.Groups[2].Success ? m.Groups[2].Value : m.Groups[3].Value.Trim();
                if (src.Length == 0 || src.IndexOfAny(Path.GetInvalidPathChars()) >= 0)
                {
                    html.Append("<p><i>" + Esc(m.Groups[1].Value) + "</i>（圖片路徑無效）</p>");
                    continue;
                }
                string p = Path.IsPathRooted(src) ? src : Path.Combine(folder, src.Replace('/', '\\'));
                images.Add(p);
                html.Append("<p>[[IMG" + (images.Count - 1) + "]]<br/><i>" + Esc(m.Groups[1].Value) + "</i></p>");
                continue;
            }
            if ((m = Regex.Match(line, @"^(\s*)([-*+]|\d+[.)])\s+(.*)$")).Success)
            {
                closePara();
                int depth = m.Groups[1].Value.Replace("\t", "    ").Length / 2 + 1;
                string tag = char.IsDigit(m.Groups[2].Value[0]) ? "ol" : "ul";
                if (depth > stack.Count) { while (stack.Count < depth) { html.Append("<" + tag + "><li>"); stack.Push(tag); } }
                else { closeLists(depth); html.Append("</li><li>"); }
                html.Append(Inline(m.Groups[3].Value));
                continue;
            }
            if (stack.Count > 0) { html.Append("<br/>" + Inline(line.Trim())); continue; }
            if (!para) { html.Append("<p>"); para = true; } else html.Append("<br/>");
            html.Append(Inline(line));
        }
        closePara(); closeLists(0);
        html.Append("</body></html>");
        return html.ToString();
    }

    [STAThread]
    static int Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        string inputArg = null;
        foreach (string a in args) { if (a == "--no-open") noOpen = true; else if (inputArg == null) inputArg = a.TrimEnd('\\', '"'); }
        if (string.IsNullOrEmpty(inputArg)) inputArg = Environment.CurrentDirectory;

        string md = null;
        if (File.Exists(inputArg) && inputArg.EndsWith(".md", StringComparison.OrdinalIgnoreCase))
        {
            md = Path.GetFullPath(inputArg);
            folder = Path.GetDirectoryName(md);
        }
        else
        {
            folder = inputArg;
            string defaultMd = Path.Combine(folder, "會議筆記.md");
            if (File.Exists(defaultMd))
            {
                md = defaultMd;
            }
            else if (Directory.Exists(folder))
            {
                string best = null;
                DateTime bestTime = DateTime.MinValue;
                foreach (string f in Directory.GetFiles(folder, "*會議筆記*.md"))
                {
                    DateTime t = File.GetLastWriteTimeUtc(f);
                    if (best == null || t > bestTime) { best = f; bestTime = t; }
                }
                md = best;
            }
        }
        if (string.IsNullOrEmpty(md) || !File.Exists(md)) return Fail("找不到筆記檔：" + (md ?? Path.Combine(folder ?? "", "會議筆記.md")));

        string tmp = Path.Combine(Path.GetTempPath(), "meet_notes_" + Guid.NewGuid().ToString("N") + ".html");
        File.WriteAllText(tmp, ToHtml(File.ReadAllLines(md, Encoding.UTF8)), new UTF8Encoding(true));

        string stem = Path.GetFileNameWithoutExtension(md);
        string outPath = Path.Combine(folder, stem + ".docx");
        try { if (File.Exists(outPath)) using (File.Open(outPath, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { } }
        catch (IOException) { outPath = Path.Combine(folder, stem + "_" + DateTime.Now.ToString("HHmmss") + ".docx"); }

        Console.WriteLine("正在用 Word 轉換，請稍候…");
        dynamic word = null;
        try
        {
            Type t = Type.GetTypeFromProgID("Word.Application");
            if (t == null) return Fail("這台電腦沒有安裝 Microsoft Word，無法輸出 .docx。");
            word = Activator.CreateInstance(t);
            word.Visible = false; word.DisplayAlerts = 0;
            dynamic doc = word.Documents.Open(tmp, false, false, false);
            float maxW = (float)(doc.PageSetup.PageWidth - doc.PageSetup.LeftMargin - doc.PageSetup.RightMargin);
            for (int i = 0; i < images.Count; i++)
            {
                dynamic rng = doc.Content;
                dynamic find = rng.Find;
                find.ClearFormatting();
                if (!(bool)find.Execute("[[IMG" + i + "]]")) continue;
                rng.Text = "";
                if (!File.Exists(images[i])) { rng.Text = "（找不到圖片：" + Path.GetFileName(images[i]) + "）"; continue; }
                dynamic pic = doc.InlineShapes.AddPicture(images[i], false, true, rng);
                if ((float)pic.Width > maxW) { pic.LockAspectRatio = -1; pic.Width = maxW; }
            }
            doc.SaveAs2(outPath, 16);
            doc.Close(false);
        }
        catch (Exception ex)
        {
            try { if (word != null) word.Quit(false); } catch { }
            try { File.Delete(tmp); } catch { }
            return Fail("轉換失敗：" + ex.Message);
        }
        try { word.Quit(false); } catch { }
        try { System.Runtime.InteropServices.Marshal.FinalReleaseComObject(word); } catch { }
        word = null; GC.Collect(); GC.WaitForPendingFinalizers();
        try { File.Delete(tmp); } catch { }
        Console.ForegroundColor = ConsoleColor.Green; Console.WriteLine("已輸出：" + outPath); Console.ResetColor();
        if (!noOpen) System.Diagnostics.Process.Start(outPath);
        return 0;
    }
}