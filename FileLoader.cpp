#include <fstream>
#include <iostream>
#include <string>
#include <vector>

using namespace std;

struct Data {
	double Frequency;
	double dB;
	double Phase;
};

int main(int argc, char* argv[])
{

	string path = "data.txt";

	ifstream file(path);
	if (!file) {
		cerr << "Error: file not opened." << endl;
		return 1;
	}
	vector< Data > dataVector;
	Data temp;

	while (file >> temp.Frequency >> temp.dB >> temp.Phase) {
		dataVector.push_back(temp);
	}

	for (const auto& p : dataVector) {
		std::cout
			<< p.Frequency << " "
			<< p.dB << " "
			<< p.Phase << '\n';
	}

}
