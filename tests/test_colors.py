"""The selected menu/tab style is readable on an eight-color Linux console."""
import importlib.util
import pathlib
import unittest
from unittest.mock import MagicMock, patch

spec=importlib.util.spec_from_file_location("kdc_colors",pathlib.Path(__file__).resolve().parents[1]/"src"/"konndcui.py")
kdc=importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)

class ColorTests(unittest.TestCase):
    def test_selected_color_pair_is_yellow_black_and_bold(self):
        win=MagicMock()
        win.getch.return_value=ord("q")
        win.getmaxyx.return_value=(30,100)
        screen=kdc.Screen(win,MagicMock(demo=True))
        with patch.object(screen,"draw"),patch.object(kdc.curses,"curs_set"),patch.object(kdc.curses,"has_colors",return_value=True),patch.object(kdc.curses,"start_color"),patch.object(kdc.curses,"init_pair") as init,patch.object(kdc.curses,"color_pair",side_effect=lambda n:n<<8):
            screen.start()
        init.assert_any_call(7,kdc.curses.COLOR_YELLOW,kdc.curses.COLOR_BLACK)
        screen.put(7,2,"> Selected","selected",True)
        args=win.addnstr.call_args.args
        self.assertEqual(args[-1],screen.colors["selected"] | kdc.curses.A_BOLD)

    def test_modal_highlights_in_single_refresh(self):
        win=MagicMock()
        win.getmaxyx.return_value=(30,100)
        screen=kdc.Screen(win,MagicMock(demo=True))
        with patch.object(screen,"put") as put,patch.object(screen,"band"):
            screen.modal("SELECT",["Header","",""," > 1. Mirror","   2. Single"],selected_line=3)
        put.assert_any_call(7,2," > 1. Mirror","selected",True)
        put.assert_any_call(8,2,"   2. Single","normal",False)
        self.assertEqual(win.refresh.call_count,1)

if __name__=="__main__":
    unittest.main()
