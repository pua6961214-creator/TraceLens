import unittest
import duet


class Collaboration(unittest.TestCase):
    def setUp(self):
        self.payload = dict(history=[], observations={"read_log":"L2 | error: missing type"}, available=["read_diff"])
        self.opinion = dict(role="analyst", label="compile", reason="missing type", evidence=["L2"], probe="finish")

    def test_independent_reviewer_receives_prior_opinion_and_new_lines(self):
        self.payload["history"] = [self.opinion]
        self.payload["observations"]["read_diff"] = "D9 | - class Product{}"
        def answer(role, lines, options, history):
            self.assertEqual(role,"reviewer")
            self.assertEqual(options,["finish"])
            self.assertIn("D9",lines)
            self.assertEqual(history,[self.opinion])
            return dict(label="compile", log="L2", support="D9", probe="finish",reason="deleted type"), {}
        entry = duet.turn(self.payload, answer)
        self.assertEqual(duet.resolve([self.opinion,entry])["evidence"],["L2","D9"])

    def test_disagreement(self):
        second = dict(self.opinion, role="reviewer",label="dependency")
        decision = duet.resolve([self.opinion,second])
        self.assertEqual((decision["label"],decision["state"]),("unknown","conflict"))

    def test_unknown_reference_is_rejected(self):
        for field, value in [("support","T9"),("log","L88"),("probe","run_shell")]:
            def forged(*_):
                data = dict(label="compile", log="L2", support="none",probe="finish",reason="x")
                data[field] = value
                return data, {}
            with self.assertRaises(ValueError):
                duet.turn(self.payload,forged)

    def test_missing_test_material(self):
        first=dict(self.opinion,label="test")
        decision=duet.resolve([first,dict(first,role="reviewer")])
        self.assertEqual(decision["state"],"insufficient")

    def test_bounded_window(self):
        huge="\n".join("L%d | %s"%(i,"a"*300) for i in range(1,1000))
        result=duet.select_lines({"read_log":huge+"\nL1000 | SyntaxError: missing colon"})
        self.assertIn("L1000",result)
        self.assertLessEqual(sum(len(s) for s in result.values()),1150)

    def test_turn_budget(self):
        self.payload["history"] = [self.opinion]*3
        with self.assertRaises(ValueError):
            duet.turn(self.payload)

if __name__=="__main__":
    unittest.main()
