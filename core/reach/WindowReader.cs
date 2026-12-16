// The windows on this computer, for core/reach/laptop.py: what they show, as a screen reader
// is told it, and presses at a point. A line in on standard input, a line of JSON out.
// Compiled by PowerShell when it starts, so the C# is the old kind (version 5).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;

namespace Mikey
{
    public static class WindowReader
    {
        const int Most = 1500;

        [StructLayout(LayoutKind.Sequential)] struct Box { public int L, T, R, B; }
        [StructLayout(LayoutKind.Sequential)] struct Spot { public int X, Y; }
        delegate bool Each(IntPtr window, IntPtr _);
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr how);
        [DllImport("user32.dll")] static extern bool EnumWindows(Each each, IntPtr _);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window, uint which);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out Box box);
        [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Spot spot);
        [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
        [DllImport("user32.dll")] static extern void mouse_event(uint what, int x, int y, int amount, UIntPtr _);
        [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr window, IntPtr canvas, uint how);

        /// The window and everything that belongs to it, boxes and menus first: they are on top.
        static List<IntPtr> Family(IntPtr window)
        {
            var all = new List<IntPtr>();
            EnumWindows((w, _) => {
                Box b;
                if (w != window && IsWindowVisible(w) && GetAncestor(w, 3) == window
                    && GetWindowRect(w, out b) && b.R > b.L && b.B > b.T) all.Add(w);
                return true;
            }, IntPtr.Zero);
            all.Add(window);
            return all;
        }

        static object Look(IntPtr window)
        {
            var cache = new CacheRequest { AutomationElementMode = AutomationElementMode.None };
            foreach (var p in new AutomationProperty[] {
                AutomationElement.NameProperty, AutomationElement.ControlTypeProperty,
                AutomationElement.BoundingRectangleProperty, AutomationElement.IsPasswordProperty,
                AutomationElement.HasKeyboardFocusProperty, AutomationElement.AutomationIdProperty,
                AutomationElement.IsEnabledProperty, AutomationElement.HelpTextProperty,
                ValuePattern.ValueProperty, ValuePattern.IsReadOnlyProperty, TogglePattern.ToggleStateProperty,
            }) cache.Add(p);
            var shown = new AndCondition(Automation.ControlViewCondition,
                new PropertyCondition(AutomationElement.IsOffscreenProperty, false));
            var parts = new List<object>();
            int before = -1;
            string failed = "";
            // A browser builds its list only once somebody asks: look until it stops growing.
            for (int i = 0; i < 8 && parts.Count != before; i++)
            {
                if (i > 0) Thread.Sleep(250);
                before = parts.Count;
                parts.Clear();
                    foreach (var w in Family(window))
                    {
                        AutomationElementCollection found;
                        try
                        {
                            var top = AutomationElement.FromHandle(w);
                            using (cache.Activate()) found = top.FindAll(TreeScope.Subtree, shown);
                        }
                        catch (Exception e) { failed = e.Message; continue; }
                        foreach (AutomationElement e in found)
                        {
                            if (parts.Count >= Most) break;
                            var c = e.Cached;
                            var r = c.BoundingRectangle;
                            if (r.IsEmpty || r.Width < 1 || r.Height < 1) continue;
                            object value = e.GetCachedPropertyValue(ValuePattern.ValueProperty, true);
                            object fixedText = e.GetCachedPropertyValue(ValuePattern.IsReadOnlyProperty, true);
                            object on = e.GetCachedPropertyValue(TogglePattern.ToggleStateProperty, true);
                            parts.Add(new object[] {
                                c.ControlType.ProgrammaticName.Replace("ControlType.", ""), c.Name ?? "",
                                c.AutomationId ?? "", (int)r.Left, (int)r.Top, (int)r.Right, (int)r.Bottom,
                                c.IsPassword, c.HasKeyboardFocus, c.IsEnabled,
                                c.IsPassword ? "" : value as string ?? "", fixedText is bool && (bool)fixedText,
                                on is ToggleState ? (int)(ToggleState)on : -1, c.HelpText ?? "",
                            });
                        }
                    }
            }
            Box b;
            GetWindowRect(window, out b);
            return new { wrong = parts.Count == 0 ? failed : "", parts = parts, box = new[] { b.L, b.T, b.R, b.B } };
        }

        /// Only this window, even if something else lies over it.
        static object Picture(IntPtr window, int wide)
        {
            Box b;
            GetWindowRect(window, out b);
            using (var all = new Bitmap(b.R - b.L, b.B - b.T))
            {
                using (var g = Graphics.FromImage(all))
                {
                    IntPtr canvas = g.GetHdc();
                    PrintWindow(window, canvas, 2);
                    g.ReleaseHdc(canvas);
                }
                wide = Math.Min(wide, all.Width);
                using (var small = new Bitmap(wide, Math.Max(1, all.Height * wide / all.Width)))
                using (var kept = new MemoryStream())
                {
                    using (var g = Graphics.FromImage(small))
                    {
                        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                        g.DrawImage(all, 0, 0, small.Width, small.Height);
                    }
                    small.Save(kept, ImageFormat.Jpeg);
                    return new { picture = Convert.ToBase64String(kept.ToArray()), wide = small.Width, tall = small.Height };
                }
            }
        }

        static bool Ours(IntPtr window, int x, int y)
        {
            return GetAncestor(WindowFromPoint(new Spot { X = x, Y = y }), 3) == window;
        }

        static object Press(IntPtr window, string how, int x, int y, int toX, int toY)
        {
            if (!Ours(window, x, y) || (how == "drag" && !Ours(window, toX, toY)))
                return new { wrong = "something else is in front of that spot" };
            SetCursorPos(x, y);
            Thread.Sleep(60);
            if (how == "up" || how == "down")
                for (int i = 0; i < 5; i++) { mouse_event(0x800, 0, 0, how == "up" ? 120 : -120, UIntPtr.Zero); Thread.Sleep(30); }
            else if (how == "drag")
            {
                mouse_event(2, 0, 0, 0, UIntPtr.Zero);
                for (int i = 1; i <= 12; i++) { SetCursorPos(x + (toX - x) * i / 12, y + (toY - y) * i / 12); Thread.Sleep(20); }
                mouse_event(4, 0, 0, 0, UIntPtr.Zero);
            }
            else
                for (int i = 0; i < (how == "double" ? 2 : 1); i++)
                {
                    mouse_event(how == "right" ? 8u : 2u, 0, 0, 0, UIntPtr.Zero);
                    mouse_event(how == "right" ? 16u : 4u, 0, 0, 0, UIntPtr.Zero);
                    Thread.Sleep(60);
                }
            return new { wrong = "" };
        }

        public static void Run()
        {
            SetThreadDpiAwarenessContext(new IntPtr(-4)); // real pixels on every screen
            var json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
            var said = new StreamWriter(Console.OpenStandardOutput(), new System.Text.UTF8Encoding(false)) { AutoFlush = true };
            for (string line; (line = Console.In.ReadLine()) != null; )
            {
                object answer;
                try
                {
                    var a = line.Split(' ');
                    var window = new IntPtr(long.Parse(a[1]));
                    answer = a[0] == "look" ? Look(window)
                        : a[0] == "picture" ? Picture(window, int.Parse(a[2]))
                        : Press(window, a[2], int.Parse(a[3]), int.Parse(a[4]), int.Parse(a[5]), int.Parse(a[6]));
                }
                catch (Exception e) { answer = new { wrong = e.Message }; }
                said.WriteLine(json.Serialize(answer));
            }
        }
    }
}
