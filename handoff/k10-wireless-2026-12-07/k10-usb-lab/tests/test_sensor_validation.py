import unittest
from validate_sensors import summarize, valid_value


class SensorValidationTests(unittest.TestCase):
    def test_rejects_nonfinite_and_invalid_humidity(self):
        self.assertFalse(valid_value('light', float('nan')))
        self.assertFalse(valid_value('temperature_c', float('inf')))
        self.assertFalse(valid_value('humidity_percent', 101))
        self.assertFalse(valid_value('acceleration', [1, 2]))
        self.assertFalse(valid_value('acceleration', [1, 2, float('nan')]))

    def test_zero_button_is_valid_without_claiming_press_test(self):
        result = summarize([{'time': 1, 'sensors': {'button_a': {'ok': True, 'value': 0}}}])
        self.assertTrue(result['button_a']['read_pass'])
        self.assertFalse(result['button_a']['both_states_observed'])
        self.assertFalse(result['temperature_c']['read_pass'])

    def test_error_is_retained_and_transitions_reported(self):
        samples = [{'time': n, 'sensors': {'button_a': item}} for n, item in enumerate([
            {'ok': True, 'value': 0}, {'ok': False, 'error': 'I2C timeout'}, {'ok': True, 'value': 1}])]
        result = summarize(samples)['button_a']
        self.assertFalse(result['read_pass'])
        self.assertTrue(result['both_states_observed'])
        self.assertEqual(result['errors'][0]['error'], 'I2C timeout')
        self.assertEqual(result['valid_reads'], 2)
