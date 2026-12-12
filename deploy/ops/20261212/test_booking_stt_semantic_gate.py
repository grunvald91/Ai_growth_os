"""Verify the cutover's narrow synthetic command equivalence rules offline."""
import ast
import re
import runpy
from pathlib import Path
import unittest

PATH=Path(__file__).with_name("booking_stt_turbo_cutover.py")

class SemanticGateTest(unittest.TestCase):
    def test_candidate_live_same_rules(self):
        module=runpy.run_path(str(PATH))
        gates=[]
        for name in ("CANDIDATE","LIVE"):
            parsed=ast.parse(module[name])
            defs=[x for x in parsed.body if isinstance(x,ast.FunctionDef) and x.name in ("norm","phrase_check")]
            scope={"re":re}
            exec(compile(ast.Module(body=defs,type_ignores=[]),name,"exec"),scope)
            gates.append(scope["phrase_check"])
        for check in gates:
            for phrase in ("Нет, не отменяй запись, перенеси на 16:45",
                           "Не отменяйте запись, перенесите её на 16 45",
                           "Нет, не надо отменять запись, перенеси на 16 часов 45 минут",
                           "Не отменяй запись перенеси на шестнадцать сорок пять"):
                self.assertTrue(check("correction",phrase)["pass"],phrase)
            for phrase in ("Отменяй запись перенеси на 16:45",
                           "Не отменяй запись перенеси на 16:15",
                           "Не отменяй запись не переноси на 16:45",
                           "Не отменяй запись перенеси на 16:45 и отмени запись",
                           "Перенеси запись на 16:45",
                           "Не отменяй запись перенеси на 16",
                           "Не отменяй запись перенеси на 16:450",
                           ""):
                self.assertFalse(check("correction",phrase)["pass"],phrase)
            self.assertTrue(check("catalogue","Покажите список услуг!")["pass"])
            self.assertFalse(check("catalogue","Удали список услуг")["pass"])

if __name__=="__main__":
    unittest.main()
